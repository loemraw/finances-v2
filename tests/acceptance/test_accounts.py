"""Black-box acceptance tests for manual Assets, Accounts, Holdings, and Snapshots API."""

from __future__ import annotations

import itertools
import re
import time
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack

ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

ASSET_KEYS = {"id", "name", "symbol", "notes", "created_at", "updated_at"}
ACCOUNT_KEYS = {
    "id",
    "name",
    "source",
    "institution_name",
    "mask",
    "status",
    "archived_at",
    "include_in_net_worth",
    "notes",
    "created_at",
    "updated_at",
    "holdings",
}
HOLDING_KEYS = {
    "id",
    "account_id",
    "asset",
    "source",
    "quantity",
    "market_value_cents",
    "valuation_currency",
    "as_of",
    "notes",
    "created_at",
    "updated_at",
}
SNAPSHOT_KEYS = {
    "id",
    "holding_id",
    "quantity",
    "market_value_cents",
    "valuation_currency",
    "as_of",
    "source",
    "note",
    "created_at",
}

ASSET_TABLES = {"asset", "assets"}
ACCOUNT_TABLES = {"account", "accounts"}
HOLDING_TABLES = {"holding", "holdings"}
SNAPSHOT_TABLES = {"holding_snapshot", "holding_snapshots"}

_TAG_COUNTER = itertools.count(1)


def _next_tag(prefix: str) -> str:
    return f"{prefix}-{next(_TAG_COUNTER):04d}"


def _next_symbol(prefix: str) -> str:
    return f"{prefix}{next(_TAG_COUNTER):04d}"


def _assert_utc_timestamp(value: object) -> None:
    assert isinstance(value, str), f"Expected UTC ISO string, got {value!r}"
    assert ISO_UTC_RE.match(value), (
        f"Timestamp {value!r} does not match YYYY-MM-DDTHH:MM:SSZ"
    )
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None


def _assert_canonical_quantity(value: object) -> None:
    assert isinstance(value, str), f"Expected quantity string, got {value!r}"
    assert "e" not in value.lower(), f"Scientific notation not allowed: {value!r}"
    dec = Decimal(value)
    assert dec.is_finite()
    if dec == 0:
        assert value == "0", f"Zero quantity must be canonical '0', got {value!r}"
    elif "." in value:
        assert not value.endswith("0"), (
            f"Trailing fractional zero in quantity: {value!r}"
        )


def _assert_asset_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == ASSET_KEYS
    assert isinstance(data["id"], int)
    assert isinstance(data["name"], str) and data["name"] != ""
    assert data["symbol"] is None or isinstance(data["symbol"], str)
    assert data["notes"] is None or isinstance(data["notes"], str)
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])


def _assert_holding_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == HOLDING_KEYS
    assert isinstance(data["id"], int)
    assert isinstance(data["account_id"], int)
    assert isinstance(data["asset"], dict)
    _assert_asset_shape(data["asset"])
    assert data["source"] == "manual"
    _assert_canonical_quantity(data["quantity"])
    assert data["market_value_cents"] is None or (
        isinstance(data["market_value_cents"], int)
        and not isinstance(data["market_value_cents"], bool)
    )
    assert data["valuation_currency"] is None or isinstance(
        data["valuation_currency"], str
    )
    if data["market_value_cents"] is None:
        assert data["valuation_currency"] is None
    else:
        assert isinstance(data["valuation_currency"], str)
        assert re.match(r"^[A-Z]{3}$", data["valuation_currency"])
    if data["as_of"] is not None:
        _assert_utc_timestamp(data["as_of"])
    assert data["notes"] is None or isinstance(data["notes"], str)
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])


def _assert_account_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == ACCOUNT_KEYS
    assert isinstance(data["id"], int)
    assert isinstance(data["name"], str) and data["name"] != ""
    assert data["source"] == "manual"
    assert data["institution_name"] is None or isinstance(data["institution_name"], str)
    assert data["mask"] is None or isinstance(data["mask"], str)
    assert data["status"] in {"active", "archived"}
    if data["status"] == "active":
        assert data["archived_at"] is None
    else:
        _assert_utc_timestamp(data["archived_at"])
    assert isinstance(data["include_in_net_worth"], bool)
    assert data["notes"] is None or isinstance(data["notes"], str)
    _assert_utc_timestamp(data["created_at"])
    _assert_utc_timestamp(data["updated_at"])
    assert isinstance(data["holdings"], list)
    for holding in data["holdings"]:
        _assert_holding_shape(holding)
        assert holding["account_id"] == data["id"]


def _assert_snapshot_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == SNAPSHOT_KEYS
    assert isinstance(data["id"], int)
    assert isinstance(data["holding_id"], int)
    _assert_canonical_quantity(data["quantity"])
    assert data["market_value_cents"] is None or (
        isinstance(data["market_value_cents"], int)
        and not isinstance(data["market_value_cents"], bool)
    )
    assert data["valuation_currency"] is None or isinstance(
        data["valuation_currency"], str
    )
    if data["market_value_cents"] is None:
        assert data["valuation_currency"] is None
    else:
        assert isinstance(data["valuation_currency"], str)
        assert re.match(r"^[A-Z]{3}$", data["valuation_currency"])
    _assert_utc_timestamp(data["as_of"])
    assert data["source"] == "manual"
    assert data["note"] is None or isinstance(data["note"], str)
    _assert_utc_timestamp(data["created_at"])


def _head_commit_id(client: httpx.Client) -> int | None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    head_id = payload["head_commit_id"]
    assert head_id is None or isinstance(head_id, int)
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


def _has_patch(
    commit: dict[str, Any],
    *,
    tables: set[str],
    op: str,
    row_pk: int | str,
) -> bool:
    expected_pk = str(row_pk)
    return any(
        p["table_name"] in tables and p["op"] == op and str(p["row_pk"]) == expected_pk
        for p in commit["patches"]
    )


def _create_asset(
    client: httpx.Client,
    *,
    name: str | None = None,
    symbol: str | None = None,
    notes: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name if name is not None else _next_tag("Asset")}
    if symbol is not None:
        body["symbol"] = symbol
    if notes is not None:
        body["notes"] = notes
    if reason is not None:
        body["reason"] = reason
    resp = client.post("/api/assets", json=body)
    assert resp.status_code == 201, resp.text
    asset = resp.json()
    assert isinstance(asset, dict)
    _assert_asset_shape(asset)
    return asset


def _create_account(
    client: httpx.Client,
    *,
    name: str | None = None,
    initial_holdings: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name if name is not None else _next_tag("Account"),
        **extra,
    }
    if initial_holdings is not None:
        body["initial_holdings"] = initial_holdings
    resp = client.post("/api/accounts", json=body)
    assert resp.status_code == 201, resp.text
    account = resp.json()
    assert isinstance(account, dict)
    _assert_account_shape(account)
    return account


@pytest.fixture(scope="module")
def mutable_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """Isolated empty-seeded stack dedicated to mutating acceptance tests."""
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-accounts.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def client(mutable_stack: LiveStack) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=mutable_stack.app_url, timeout=10.0) as http_client:
        yield http_client


# ---------------------------------------------------------------------------
# Seed profile tests (strictly read-only on empty_live_stack and live_stack)
# ---------------------------------------------------------------------------


def test_empty_seed_profile_starts_with_zero_assets_and_accounts(
    empty_live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=empty_live_stack.app_url, timeout=10.0) as empty_client:
        health = empty_client.get("/api/health")
        assert health.status_code == 200
        health_payload = health.json()
        assert health_payload["status"] == "ok"
        assert health_payload["head_commit_id"] is None
        assert health_payload["commit_count"] == 0

        settings_resp = empty_client.get("/api/settings")
        assert settings_resp.status_code == 200
        assert settings_resp.json() == []

        assets_resp = empty_client.get("/api/assets")
        assert assets_resp.status_code == 200
        assert assets_resp.json() == []

        active_resp = empty_client.get("/api/accounts")
        assert active_resp.status_code == 200
        assert active_resp.json() == []

        all_resp = empty_client.get(
            "/api/accounts", params={"include_archived": "true"}
        )
        assert all_resp.status_code == 200
        assert all_resp.json() == []


def test_realistic_seed_profile_provides_expected_assets_accounts_snapshots_and_single_commit(
    live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10.0) as seed_client:
        health = seed_client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["head_commit_id"] == 1
        assert health["commit_count"] == 1

        commits_resp = seed_client.get("/api/history/commits", params={"limit": 10})
        assert commits_resp.status_code == 200
        commits = commits_resp.json()
        assert len(commits) == 1
        assert commits[0]["id"] == 1
        assert commits[0]["parent_id"] is None
        assert len(commits[0]["patches"]) > 0

        assets_resp = seed_client.get("/api/assets")
        assert assets_resp.status_code == 200
        assets = assets_resp.json()
        assert len(assets) >= 3
        for asset in assets:
            _assert_asset_shape(asset)
        symbols = {asset["symbol"] for asset in assets}
        assert "USD" in symbols
        assert "VTI" in symbols
        assert None in symbols

        active_resp = seed_client.get("/api/accounts")
        assert active_resp.status_code == 200
        active_accounts = active_resp.json()
        assert len(active_accounts) >= 4

        pos_usd_ids: set[int] = set()
        neg_usd_ids: set[int] = set()
        brokerage_ids: set[int] = set()
        real_asset_ids: set[int] = set()

        for account in active_accounts:
            _assert_account_shape(account)
            assert account["status"] == "active"
            assert account["archived_at"] is None

            holdings = account["holdings"]
            symbols_in_acct = {h["asset"]["symbol"] for h in holdings}
            has_valued_vti = False

            for holding in holdings:
                snaps_resp = seed_client.get(
                    f"/api/accounts/{account['id']}/holdings/{holding['id']}/snapshots"
                )
                assert snaps_resp.status_code == 200
                snaps = snaps_resp.json()
                for snap in snaps:
                    _assert_snapshot_shape(snap)
                    assert snap["holding_id"] == holding["id"]
                assert [(s["as_of"], s["id"]) for s in snaps] == sorted(
                    [(s["as_of"], s["id"]) for s in snaps],
                    reverse=True,
                )
                if snaps:
                    latest_snap = snaps[0]
                    assert holding["quantity"] == latest_snap["quantity"]
                    assert (
                        holding["market_value_cents"]
                        == latest_snap["market_value_cents"]
                    )
                    assert (
                        holding["valuation_currency"]
                        == latest_snap["valuation_currency"]
                    )
                    assert holding["as_of"] == latest_snap["as_of"]

                sym = holding["asset"]["symbol"]
                qty = Decimal(holding["quantity"])
                if sym == "USD" and qty > 0 and len(snaps) >= 2:
                    pos_usd_ids.add(account["id"])
                if sym == "USD" and qty < 0 and len(snaps) >= 2:
                    neg_usd_ids.add(account["id"])
                if (
                    sym == "VTI"
                    and holding["market_value_cents"] is not None
                    and holding["valuation_currency"] is not None
                ):
                    has_valued_vti = True
                if (
                    sym is None
                    and holding["quantity"] == "1"
                    and holding["market_value_cents"] is not None
                    and holding["valuation_currency"] is not None
                ):
                    real_asset_ids.add(account["id"])

            if "USD" in symbols_in_acct and "VTI" in symbols_in_acct and has_valued_vti:
                brokerage_ids.add(account["id"])

        assert any(
            len({a_pos, a_neg, a_brok, a_real}) == 4
            for a_pos in pos_usd_ids
            for a_neg in neg_usd_ids
            for a_brok in brokerage_ids
            for a_real in real_asset_ids
        ), (
            "Expected 4 distinct active seeded accounts covering positive USD (>=2 snaps), "
            "negative USD (>=2 snaps), USD+VTI brokerage with valuation, and real asset "
            f"(qty='1' with valuation). Found: pos={pos_usd_ids}, neg={neg_usd_ids}, "
            f"brokerage={brokerage_ids}, real_asset={real_asset_ids}"
        )

        all_resp = seed_client.get("/api/accounts", params={"include_archived": "true"})
        assert all_resp.status_code == 200
        all_accounts = all_resp.json()
        archived_accounts = [a for a in all_accounts if a["status"] == "archived"]
        active_from_all = [a for a in all_accounts if a["status"] == "active"]
        assert [a["id"] for a in active_from_all] == [a["id"] for a in active_accounts]
        assert len(archived_accounts) >= 1
        assert any(len(a["holdings"]) >= 1 for a in archived_accounts)

        active_ids = {a["id"] for a in active_accounts}
        for archived in archived_accounts:
            _assert_account_shape(archived)
            assert archived["id"] not in active_ids
            assert archived["archived_at"] is not None
            get_resp = seed_client.get(f"/api/accounts/{archived['id']}")
            assert get_resp.status_code == 200
            assert get_resp.json() == archived
            for holding in archived["holdings"]:
                snaps_resp = seed_client.get(
                    f"/api/accounts/{archived['id']}/holdings/{holding['id']}/snapshots"
                )
                assert snaps_resp.status_code == 200


# ---------------------------------------------------------------------------
# Assets CRUD, normalization, uniqueness, ordering, and validation
# ---------------------------------------------------------------------------


def test_assets_crud_normalization_null_symbols_and_ledger_history(
    client: httpx.Client,
) -> None:
    sym = _next_symbol("SYM")
    prev_head = _head_commit_id(client)
    create_resp = client.post(
        "/api/assets",
        json={
            "name": f"  Equity {_next_tag('Eq')}  ",
            "symbol": f"  {sym.lower()}  ",
            "notes": "  Core index holding  ",
            "reason": "  Create tracked equity asset  ",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    _assert_asset_shape(created)
    assert not created["name"].startswith(" ")
    assert not created["name"].endswith(" ")
    assert created["symbol"] == sym
    assert created["notes"] == "Core index holding"

    commit = _assert_new_commit(
        client, prev_head, expected_reason="Create tracked equity asset"
    )
    assert _has_patch(commit, tables=ASSET_TABLES, op="insert", row_pk=created["id"])

    get_resp = client.get(f"/api/assets/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json() == created

    assert client.get("/api/assets/99999999").status_code == 404
    assert client.get("/api/assets/999999999999999999999999").status_code == 404

    # Multiple assets with null symbol (omitted, explicit null, blank) are all allowed.
    shared_name = _next_tag("RealProperty")
    null_omitted = _create_asset(client, name=shared_name)
    assert null_omitted["symbol"] is None
    null_explicit_resp = client.post(
        "/api/assets",
        json={"name": shared_name, "symbol": None, "notes": "   "},
    )
    assert null_explicit_resp.status_code == 201
    null_explicit = null_explicit_resp.json()
    assert null_explicit["symbol"] is None
    assert null_explicit["notes"] is None

    null_blank_resp = client.post(
        "/api/assets",
        json={"name": shared_name, "symbol": "   \t  ", "notes": ""},
    )
    assert null_blank_resp.status_code == 201
    null_blank = null_blank_resp.json()
    assert null_blank["symbol"] is None
    assert null_blank["notes"] is None
    assert len({null_omitted["id"], null_explicit["id"], null_blank["id"]}) == 3

    # Partial PATCH preserves omitted fields and records default reason when omitted.
    prev_head = _head_commit_id(client)
    patch_notes_resp = client.patch(
        f"/api/assets/{created['id']}",
        json={"notes": "  Updated notes  "},
    )
    assert patch_notes_resp.status_code == 200
    patched = patch_notes_resp.json()
    _assert_asset_shape(patched)
    assert patched["name"] == created["name"]
    assert patched["symbol"] == sym
    assert patched["notes"] == "Updated notes"
    assert patched["created_at"] == created["created_at"]
    patch_commit = _assert_new_commit(client, prev_head)
    assert _has_patch(
        patch_commit, tables=ASSET_TABLES, op="update", row_pk=created["id"]
    )

    # Patching an asset with its own symbol (lowercase) must NOT self-conflict.
    self_sym_resp = client.patch(
        f"/api/assets/{created['id']}",
        json={"symbol": sym.lower(), "name": f"  {created['name']} Renamed  "},
    )
    assert self_sym_resp.status_code == 200
    assert self_sym_resp.json()["symbol"] == sym
    assert self_sym_resp.json()["name"] == f"{created['name']} Renamed"

    # Clearing symbol & notes via explicit null frees the symbol for reuse.
    prev_head = _head_commit_id(client)
    clear_resp = client.patch(
        f"/api/assets/{created['id']}",
        json={"symbol": None, "notes": None, "reason": "Clear symbol and notes"},
    )
    assert clear_resp.status_code == 200
    cleared = clear_resp.json()
    assert cleared["symbol"] is None
    assert cleared["notes"] is None
    _assert_new_commit(client, prev_head, expected_reason="Clear symbol and notes")

    reused = _create_asset(client, name=_next_tag("ReusedSymbol"), symbol=sym)
    assert reused["symbol"] == sym

    # Whitespace-only strings also clear nullable fields on PATCH.
    ws_clear = client.patch(
        f"/api/assets/{reused['id']}",
        json={"symbol": "   ", "notes": "   ", "reason": "Whitespace clear"},
    )
    assert ws_clear.status_code == 200
    assert ws_clear.json()["symbol"] is None
    assert ws_clear.json()["notes"] is None


def test_assets_duplicate_symbol_conflict_and_ordering(client: httpx.Client) -> None:
    sym = _next_symbol("DUP")
    first = _create_asset(client, name=_next_tag("DupFirst"), symbol=sym)
    other = _create_asset(
        client, name=_next_tag("DupOther"), symbol=_next_symbol("OTH")
    )

    # Duplicate non-null symbol on POST (exact and case-insensitive padded) -> 409, no commit.
    prev_head = _head_commit_id(client)
    for dup_val in (sym, sym.lower(), f"  {sym.lower()}  "):
        dup_resp = client.post(
            "/api/assets",
            json={"name": _next_tag("ShouldFail"), "symbol": dup_val},
        )
        assert dup_resp.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Duplicate non-null symbol on PATCH -> 409, no commit.
    conflict_patch = client.patch(
        f"/api/assets/{other['id']}",
        json={"symbol": f" {sym.lower()} "},
    )
    assert conflict_patch.status_code == 409
    assert _head_commit_id(client) == prev_head
    assert client.get(f"/api/assets/{first['id']}").json()["symbol"] == sym

    # Ordering: GET /api/assets returns name ASC, id ASC.
    prefix = _next_tag("OrdAsset")
    gamma = _create_asset(client, name=f"{prefix}-Gamma")
    alpha = _create_asset(client, name=f"{prefix}-Alpha")
    beta_first = _create_asset(client, name=f"{prefix}-Beta")
    beta_second = _create_asset(client, name=f"{prefix}-Beta")
    assert beta_first["id"] < beta_second["id"]

    list_resp = client.get("/api/assets")
    assert list_resp.status_code == 200
    all_assets = list_resp.json()
    target_ids = {gamma["id"], alpha["id"], beta_first["id"], beta_second["id"]}
    filtered_ids = [a["id"] for a in all_assets if a["id"] in target_ids]
    assert filtered_ids == [
        alpha["id"],
        beta_first["id"],
        beta_second["id"],
        gamma["id"],
    ]


def test_assets_validation_errors(client: httpx.Client) -> None:
    existing = _create_asset(client, name=_next_tag("ValidAsset"))
    prev_head = _head_commit_id(client)

    invalid_creates: list[dict[str, Any]] = [
        {},
        {"name": None},
        {"name": ""},
        {"name": "   "},
        {"name": "A" * 121},
        {"name": "BadSymSpace", "symbol": "BRK B"},
        {"name": "BadSymTab", "symbol": "BRK\tB"},
        {"name": "BadSymNewline", "symbol": "BRK\nB"},
        {"name": "BadSymLen", "symbol": "S" * 33},
        {"name": "BadNotesLen", "notes": "N" * 2001},
        {"name": "BadReasonBlank", "reason": ""},
        {"name": "BadReasonSpaces", "reason": "   "},
        {"name": "BadReasonLong", "reason": "R" * 201},
        {"name": "ExtraField", "unknown": "nope"},
    ]
    for payload in invalid_creates:
        resp = client.post("/api/assets", json=payload)
        assert resp.status_code == 422, f"Expected 422 for POST /api/assets {payload!r}"

    invalid_patches: list[dict[str, Any]] = [
        {"name": None},
        {"name": ""},
        {"name": "   "},
        {"name": "A" * 121},
        {"symbol": "HAS SPACE"},
        {"symbol": "S" * 33},
        {"notes": "N" * 2001},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "R" * 201},
        {"extra_key": 123},
    ]
    for payload in invalid_patches:
        resp = client.patch(f"/api/assets/{existing['id']}", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for PATCH /api/assets {payload!r}"
        )

    assert (
        client.patch("/api/assets/99999999", json={"notes": "missing"}).status_code
        == 404
    )
    assert _head_commit_id(client) == prev_head

    # Exact max boundary lengths succeed.
    max_sym = _next_symbol("M").ljust(32, "X")
    boundary_resp = client.post(
        "/api/assets",
        json={
            "name": "N" * 120,
            "symbol": max_sym,
            "notes": "X" * 2000,
            "reason": "R" * 200,
        },
    )
    assert boundary_resp.status_code == 201
    assert boundary_resp.json()["symbol"] == max_sym


# ---------------------------------------------------------------------------
# Accounts CRUD, soft-archive, atomic initial holdings, ordering, validation
# ---------------------------------------------------------------------------


def test_accounts_minimal_and_full_creation_with_atomic_initial_holdings(
    client: httpx.Client,
) -> None:
    # Minimal creation defaults
    prev_head = _head_commit_id(client)
    min_name = _next_tag("MinAcct")
    min_resp = client.post("/api/accounts", json={"name": f"  {min_name}  "})
    assert min_resp.status_code == 201
    minimal = min_resp.json()
    _assert_account_shape(minimal)
    assert minimal["name"] == min_name
    assert minimal["source"] == "manual"
    assert minimal["institution_name"] is None
    assert minimal["mask"] is None
    assert minimal["status"] == "active"
    assert minimal["archived_at"] is None
    assert minimal["include_in_net_worth"] is True
    assert minimal["notes"] is None
    assert minimal["holdings"] == []
    min_commit = _assert_new_commit(client, prev_head)
    assert _has_patch(
        min_commit, tables=ACCOUNT_TABLES, op="insert", row_pk=minimal["id"]
    )

    # Full creation with multiple initial holdings created atomically in ONE commit.
    # Use two distinct assets with the same name to verify holding.id ASC tie-breaking.
    prefix = _next_tag("InitHold")
    asset_z = _create_asset(client, name=f"{prefix}-Zeta", symbol=_next_symbol("Z"))
    asset_a1 = _create_asset(client, name=f"{prefix}-Alpha")
    asset_a2 = _create_asset(client, name=f"{prefix}-Alpha")

    prev_head = _head_commit_id(client)
    full_resp = client.post(
        "/api/accounts",
        json={
            "name": f"  {prefix}-Brokerage  ",
            "institution_name": "  Vanguard  ",
            "mask": "  9876  ",
            "include_in_net_worth": False,
            "notes": "  Taxable account  ",
            "reason": "  Open brokerage with 3 initial holdings  ",
            "initial_holdings": [
                {
                    "asset_id": asset_z["id"],
                    "quantity": "10.500",
                    "market_value_cents": 0,
                    "as_of": "2026-05-10T00:00:00.999999-08:00",
                    "notes": "  Holding note Z  ",
                    "note": "  Snapshot note Z  ",
                },
                {
                    "asset_id": asset_a1["id"],
                    "quantity": "1",
                    "market_value_cents": 250000,
                    "valuation_currency": " eur ",
                    "as_of": "2026-05-10T08:00:00Z",
                    "notes": "   ",
                    "note": "  Snapshot note A1  ",
                },
                {
                    "asset_id": asset_a2["id"],
                    "quantity": "-42.00",
                    "as_of": "2026-05-10T09:00:00Z",
                },
            ],
        },
    )
    assert full_resp.status_code == 201
    full = full_resp.json()
    _assert_account_shape(full)
    assert full["name"] == f"{prefix}-Brokerage"
    assert full["institution_name"] == "Vanguard"
    assert full["mask"] == "9876"
    assert full["include_in_net_worth"] is False
    assert full["notes"] == "Taxable account"
    assert len(full["holdings"]) == 3

    # Holdings ordered by asset.name ASC, holding.id ASC
    holdings = full["holdings"]
    assert [h["asset"]["name"] for h in holdings] == [
        f"{prefix}-Alpha",
        f"{prefix}-Alpha",
        f"{prefix}-Zeta",
    ]
    assert {holdings[0]["asset"]["id"], holdings[1]["asset"]["id"]} == {
        asset_a1["id"],
        asset_a2["id"],
    }
    assert holdings[0]["id"] < holdings[1]["id"]
    assert holdings[2]["asset"]["id"] == asset_z["id"]

    by_asset = {h["asset"]["id"]: h for h in holdings}
    h_z = by_asset[asset_z["id"]]
    assert h_z["quantity"] == "10.5"
    assert h_z["market_value_cents"] == 0
    assert h_z["valuation_currency"] == "USD"
    assert h_z["as_of"] == "2026-05-10T08:00:00Z"
    assert h_z["notes"] == "Holding note Z"

    h_a1 = by_asset[asset_a1["id"]]
    assert h_a1["quantity"] == "1"
    assert h_a1["market_value_cents"] == 250000
    assert h_a1["valuation_currency"] == "EUR"
    assert h_a1["notes"] is None

    h_a2 = by_asset[asset_a2["id"]]
    assert h_a2["quantity"] == "-42"
    assert h_a2["market_value_cents"] is None
    assert h_a2["valuation_currency"] is None

    # Every initial holding created an initial snapshot with matching fields and note.
    snap_ids: list[int] = []
    for holding, expected_note in (
        (h_z, "Snapshot note Z"),
        (h_a1, "Snapshot note A1"),
        (h_a2, None),
    ):
        snaps_resp = client.get(
            f"/api/accounts/{full['id']}/holdings/{holding['id']}/snapshots"
        )
        assert snaps_resp.status_code == 200
        snaps = snaps_resp.json()
        assert len(snaps) == 1
        snap = snaps[0]
        _assert_snapshot_shape(snap)
        assert snap["quantity"] == holding["quantity"]
        assert snap["market_value_cents"] == holding["market_value_cents"]
        assert snap["valuation_currency"] == holding["valuation_currency"]
        assert snap["as_of"] == holding["as_of"]
        assert snap["note"] == expected_note
        snap_ids.append(snap["id"])

    # Entire account + 3 holdings + 3 snapshots committed atomically in ONE commit.
    commit = _assert_new_commit(
        client,
        prev_head,
        expected_reason="Open brokerage with 3 initial holdings",
    )
    assert _has_patch(commit, tables=ACCOUNT_TABLES, op="insert", row_pk=full["id"])
    for holding in holdings:
        assert _has_patch(
            commit, tables=HOLDING_TABLES, op="insert", row_pk=holding["id"]
        )
    for snap_id in snap_ids:
        assert _has_patch(commit, tables=SNAPSHOT_TABLES, op="insert", row_pk=snap_id)


def test_accounts_initial_holdings_atomic_rollback_on_duplicate_or_missing_asset(
    client: httpx.Client,
) -> None:
    asset = _create_asset(client, name=_next_tag("RollbackAsset"))
    asset_two = _create_asset(client, name=_next_tag("RollbackAssetTwo"))
    prev_head = _head_commit_id(client)

    dup_name = _next_tag("ShouldNotExistDup")
    dup_resp = client.post(
        "/api/accounts",
        json={
            "name": dup_name,
            "initial_holdings": [
                {"asset_id": asset["id"], "quantity": "10"},
                {"asset_id": asset["id"], "quantity": "20"},
            ],
        },
    )
    assert dup_resp.status_code == 422

    missing_name = _next_tag("ShouldNotExistMissing")
    missing_resp = client.post(
        "/api/accounts",
        json={
            "name": missing_name,
            "initial_holdings": [
                {"asset_id": asset["id"], "quantity": "10"},
                {"asset_id": 99999999, "quantity": "5"},
            ],
        },
    )
    assert missing_resp.status_code == 404

    invalid_val_name = _next_tag("ShouldNotExistInvalid")
    invalid_resp = client.post(
        "/api/accounts",
        json={
            "name": invalid_val_name,
            "initial_holdings": [
                {"asset_id": asset["id"], "quantity": "10"},
                {"asset_id": asset_two["id"], "quantity": "not-a-number"},
            ],
        },
    )
    assert invalid_resp.status_code == 422

    assert _head_commit_id(client) == prev_head
    all_names = {
        a["name"]
        for a in client.get("/api/accounts", params={"include_archived": "true"}).json()
    }
    assert dup_name not in all_names
    assert missing_name not in all_names
    assert invalid_val_name not in all_names


def test_accounts_patch_archive_unarchive_and_delete_disallowed(
    client: httpx.Client,
) -> None:
    account = _create_account(
        client,
        name=_next_tag("LifecycleAcct"),
        institution_name="First Bank",
        mask="4321",
        include_in_net_worth=True,
        notes="Initial notes",
    )
    acct_id = account["id"]

    # Partial update preserves omitted fields.
    prev_head = _head_commit_id(client)
    patch_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"include_in_net_worth": False, "reason": "Exclude from net worth"},
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    _assert_account_shape(updated)
    assert updated["name"] == account["name"]
    assert updated["institution_name"] == "First Bank"
    assert updated["mask"] == "4321"
    assert updated["notes"] == "Initial notes"
    assert updated["include_in_net_worth"] is False
    assert updated["created_at"] == account["created_at"]
    commit = _assert_new_commit(
        client, prev_head, expected_reason="Exclude from net worth"
    )
    assert _has_patch(commit, tables=ACCOUNT_TABLES, op="update", row_pk=acct_id)

    # Explicit null clears nullable fields.
    clear_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"institution_name": None, "mask": None, "notes": None},
    )
    assert clear_resp.status_code == 200
    cleared = clear_resp.json()
    assert cleared["institution_name"] is None
    assert cleared["mask"] is None
    assert cleared["notes"] is None

    # Set values then clear via blank whitespace.
    set_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"institution_name": "Bank Two", "mask": "9999", "notes": "Some note"},
    )
    assert set_resp.status_code == 200
    ws_clear_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"institution_name": "  ", "mask": "", "notes": "\t "},
    )
    assert ws_clear_resp.status_code == 200
    assert ws_clear_resp.json()["institution_name"] is None
    assert ws_clear_resp.json()["mask"] is None
    assert ws_clear_resp.json()["notes"] is None

    # Explicit null on non-nullable fields -> 422.
    prev_head = _head_commit_id(client)
    for field in ("name", "include_in_net_worth", "status"):
        bad_null = client.patch(f"/api/accounts/{acct_id}", json={field: None})
        assert bad_null.status_code == 422, f"Expected 422 for {field}=None"
    assert _head_commit_id(client) == prev_head

    # Archive transition sets archived_at and hides account from default GET /api/accounts.
    prev_head = _head_commit_id(client)
    archive_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"status": "archived", "reason": "Close old account"},
    )
    assert archive_resp.status_code == 200
    archived = archive_resp.json()
    _assert_account_shape(archived)
    assert archived["status"] == "archived"
    assert archived["archived_at"] is not None
    original_archived_at = archived["archived_at"]
    _assert_new_commit(client, prev_head, expected_reason="Close old account")

    active_ids = {a["id"] for a in client.get("/api/accounts").json()}
    assert acct_id not in active_ids
    active_false_ids = {
        a["id"]
        for a in client.get(
            "/api/accounts", params={"include_archived": "false"}
        ).json()
    }
    assert acct_id not in active_false_ids
    all_ids = {
        a["id"]
        for a in client.get("/api/accounts", params={"include_archived": "true"}).json()
    }
    assert acct_id in all_ids
    assert client.get(f"/api/accounts/{acct_id}").status_code == 200

    # Setting status="archived" again is idempotent, preserves archived_at across
    # seconds, and does not append a spurious 0-patch ledger commit.
    time.sleep(1.1)
    prev_head = _head_commit_id(client)
    rearchive_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"status": "archived", "reason": "Idempotent archive"},
    )
    assert rearchive_resp.status_code == 200
    assert rearchive_resp.json()["status"] == "archived"
    assert rearchive_resp.json()["archived_at"] == original_archived_at
    assert _head_commit_id(client) == prev_head

    # Unarchive clears archived_at and restores account to default GET /api/accounts.
    prev_head = _head_commit_id(client)
    unarchive_resp = client.patch(
        f"/api/accounts/{acct_id}",
        json={"status": "active", "reason": "Reopen account"},
    )
    assert unarchive_resp.status_code == 200
    reopened = unarchive_resp.json()
    assert reopened["status"] == "active"
    assert reopened["archived_at"] is None
    _assert_new_commit(client, prev_head, expected_reason="Reopen account")

    assert acct_id in {a["id"] for a in client.get("/api/accounts").json()}

    # Idempotent active -> active keeps archived_at=None with no spurious commit.
    prev_head = _head_commit_id(client)
    re_active = client.patch(f"/api/accounts/{acct_id}", json={"status": "active"})
    assert re_active.status_code == 200
    assert re_active.json()["status"] == "active"
    assert re_active.json()["archived_at"] is None
    assert _head_commit_id(client) == prev_head

    # Hard DELETE is forbidden (405 Method Not Allowed) and leaves account intact.
    prev_head = _head_commit_id(client)
    delete_resp = client.delete(f"/api/accounts/{acct_id}")
    assert delete_resp.status_code == 405
    assert _head_commit_id(client) == prev_head
    assert client.get(f"/api/accounts/{acct_id}").status_code == 200

    # Missing account (including out-of-SQLite-int64-range ID) -> 404.
    assert client.get("/api/accounts/99999999").status_code == 404
    assert client.get("/api/accounts/999999999999999999999999").status_code == 404
    assert (
        client.patch("/api/accounts/99999999", json={"name": "Nope"}).status_code == 404
    )


def test_accounts_ordering_and_asset_rename_updates_holding_order(
    client: httpx.Client,
) -> None:
    prefix = _next_tag("OrdAcct")
    gamma = _create_account(client, name=f"{prefix}-Gamma")
    alpha = _create_account(client, name=f"{prefix}-Alpha")
    beta_archived = _create_account(client, name=f"{prefix}-Beta")
    beta_active = _create_account(client, name=f"{prefix}-Beta")
    assert beta_archived["id"] < beta_active["id"]

    arch_resp = client.patch(
        f"/api/accounts/{beta_archived['id']}",
        json={"status": "archived"},
    )
    assert arch_resp.status_code == 200

    target_ids = {gamma["id"], alpha["id"], beta_archived["id"], beta_active["id"]}
    active_ids = [
        a["id"] for a in client.get("/api/accounts").json() if a["id"] in target_ids
    ]
    assert active_ids == [alpha["id"], beta_active["id"], gamma["id"]]

    all_ids = [
        a["id"]
        for a in client.get("/api/accounts", params={"include_archived": "true"}).json()
        if a["id"] in target_ids
    ]
    assert all_ids == [alpha["id"], beta_archived["id"], beta_active["id"], gamma["id"]]

    # Holdings sort by asset.name ASC, holding.id ASC and reflect asset renames.
    h_prefix = _next_tag("RenameSort")
    asset_z = _create_asset(client, name=f"{h_prefix}-Zeta")
    asset_b = _create_asset(client, name=f"{h_prefix}-Beta")
    acct = _create_account(
        client,
        name=f"{h_prefix}-Account",
        initial_holdings=[
            {"asset_id": asset_z["id"], "quantity": "1"},
            {"asset_id": asset_b["id"], "quantity": "2"},
        ],
    )
    assert [h["asset"]["id"] for h in acct["holdings"]] == [
        asset_b["id"],
        asset_z["id"],
    ]

    rename_resp = client.patch(
        f"/api/assets/{asset_z['id']}",
        json={"name": f"{h_prefix}-Alpha"},
    )
    assert rename_resp.status_code == 200

    refetched = client.get(f"/api/accounts/{acct['id']}").json()
    assert [h["asset"]["id"] for h in refetched["holdings"]] == [
        asset_z["id"],
        asset_b["id"],
    ]
    assert refetched["holdings"][0]["asset"]["name"] == f"{h_prefix}-Alpha"

    # Tie-breaker must be holding.id ASC (not asset.id ASC) when two assets share a name.
    tie_name = _next_tag("SameAssetName")
    low_asset = _create_asset(client, name=tie_name)
    high_asset = _create_asset(client, name=tie_name)
    assert low_asset["id"] < high_asset["id"]
    tie_acct = _create_account(client, name=_next_tag("TieBreakAcct"))
    first_holding = client.post(
        f"/api/accounts/{tie_acct['id']}/holdings",
        json={"asset_id": high_asset["id"], "quantity": "1"},
    ).json()
    second_holding = client.post(
        f"/api/accounts/{tie_acct['id']}/holdings",
        json={"asset_id": low_asset["id"], "quantity": "2"},
    ).json()
    assert first_holding["id"] < second_holding["id"]
    tie_fetched = client.get(f"/api/accounts/{tie_acct['id']}").json()
    assert [h["id"] for h in tie_fetched["holdings"]] == [
        first_holding["id"],
        second_holding["id"],
    ]


def test_accounts_validation_errors(client: httpx.Client) -> None:
    asset = _create_asset(client, name=_next_tag("AcctValAsset"))
    account = _create_account(client, name=_next_tag("AcctVal"))
    prev_head = _head_commit_id(client)

    invalid_creates: list[dict[str, Any]] = [
        {},
        {"name": None},
        {"name": ""},
        {"name": "   "},
        {"name": "A" * 121},
        {"name": "Valid", "institution_name": "I" * 121},
        {"name": "Valid", "mask": "M" * 17},
        {"name": "Valid", "notes": "N" * 2001},
        {"name": "Valid", "reason": ""},
        {"name": "Valid", "reason": "   "},
        {"name": "Valid", "reason": "R" * 201},
        {"name": "Valid", "source": "plaid"},
        {"name": "Valid", "status": "archived"},
        {
            "name": "Valid",
            "initial_holdings": [
                {"asset_id": asset["id"], "quantity": "1", "unknown_nested": True}
            ],
        },
    ]
    for payload in invalid_creates:
        resp = client.post("/api/accounts", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for POST /api/accounts {payload!r}"
        )

    invalid_patches: list[dict[str, Any]] = [
        {"name": ""},
        {"name": "   "},
        {"name": "A" * 121},
        {"institution_name": "I" * 121},
        {"mask": "M" * 17},
        {"notes": "N" * 2001},
        {"status": "deleted"},
        {"status": ""},
        {"reason": "   "},
        {"reason": "R" * 201},
        {"source": "plaid"},
        {"archived_at": "2026-01-01T00:00:00Z"},
    ]
    for payload in invalid_patches:
        resp = client.patch(f"/api/accounts/{account['id']}", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for PATCH /api/accounts {payload!r}"
        )

    assert _head_commit_id(client) == prev_head

    # Exact max boundary lengths succeed.
    boundary_resp = client.post(
        "/api/accounts",
        json={
            "name": "A" * 120,
            "institution_name": "I" * 120,
            "mask": "M" * 16,
            "notes": "N" * 2000,
            "reason": "R" * 200,
        },
    )
    assert boundary_resp.status_code == 201


# ---------------------------------------------------------------------------
# Holdings CRUD, error handling, and archived account guards
# ---------------------------------------------------------------------------


def test_holdings_create_patch_and_error_handling(client: httpx.Client) -> None:
    asset = _create_asset(
        client, name=_next_tag("HoldAsset"), symbol=_next_symbol("HLD")
    )
    acct_one = _create_account(client, name=_next_tag("HoldAcctOne"))
    acct_two = _create_account(client, name=_next_tag("HoldAcctTwo"))

    # POST /holdings atomically creates holding + initial snapshot in ONE ledger commit.
    prev_head = _head_commit_id(client)
    create_resp = client.post(
        f"/api/accounts/{acct_one['id']}/holdings",
        json={
            "asset_id": asset["id"],
            "quantity": "15.2500",
            "market_value_cents": 305000,
            "valuation_currency": "usd",
            "as_of": "2026-06-01T12:00:00Z",
            "notes": "  Long-term position  ",
            "note": "  Opening lot  ",
            "reason": "Add initial position",
        },
    )
    assert create_resp.status_code == 201
    holding = create_resp.json()
    _assert_holding_shape(holding)
    assert holding["account_id"] == acct_one["id"]
    assert holding["asset"]["id"] == asset["id"]
    assert holding["quantity"] == "15.25"
    assert holding["market_value_cents"] == 305000
    assert holding["valuation_currency"] == "USD"
    assert holding["as_of"] == "2026-06-01T12:00:00Z"
    assert holding["notes"] == "Long-term position"

    snaps = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}/snapshots"
    ).json()
    assert len(snaps) == 1
    _assert_snapshot_shape(snaps[0])
    assert snaps[0]["note"] == "Opening lot"
    assert snaps[0]["quantity"] == "15.25"

    commit = _assert_new_commit(
        client, prev_head, expected_reason="Add initial position"
    )
    assert _has_patch(commit, tables=HOLDING_TABLES, op="insert", row_pk=holding["id"])
    assert _has_patch(
        commit, tables=SNAPSHOT_TABLES, op="insert", row_pk=snaps[0]["id"]
    )

    # Duplicate (account_id, asset_id) in same account -> 409, no commit.
    prev_head = _head_commit_id(client)
    dup_resp = client.post(
        f"/api/accounts/{acct_one['id']}/holdings",
        json={"asset_id": asset["id"], "quantity": "1"},
    )
    assert dup_resp.status_code == 409
    assert _head_commit_id(client) == prev_head

    # Same asset_id in a different account IS allowed -> 201.
    other_holding_resp = client.post(
        f"/api/accounts/{acct_two['id']}/holdings",
        json={"asset_id": asset["id"], "quantity": "2"},
    )
    assert other_holding_resp.status_code == 201
    other_holding = other_holding_resp.json()

    # Missing account or asset -> 404.
    assert (
        client.post(
            "/api/accounts/99999999/holdings",
            json={"asset_id": asset["id"], "quantity": "1"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/accounts/{acct_one['id']}/holdings",
            json={"asset_id": 99999999, "quantity": "1"},
        ).status_code
        == 404
    )

    # Extra unknown field and oversized snapshot note on POST /holdings -> 422.
    assert (
        client.post(
            f"/api/accounts/{acct_two['id']}/holdings",
            json={"asset_id": asset["id"], "quantity": "1", "bogus": 1},
        ).status_code
        == 422
    )
    extra_asset = _create_asset(client, name=_next_tag("HoldNoteLimitAsset"))
    assert (
        client.post(
            f"/api/accounts/{acct_two['id']}/holdings",
            json={"asset_id": extra_asset["id"], "quantity": "1", "note": "N" * 501},
        ).status_code
        == 422
    )

    # PATCH holding notes updates notes cleanly and preserves cached quantity/valuation/as_of.
    prev_head = _head_commit_id(client)
    patch_resp = client.patch(
        f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
        json={"notes": "  Revised thesis  ", "reason": "Update holding note"},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    _assert_holding_shape(patched)
    assert patched["notes"] == "Revised thesis"
    assert patched["quantity"] == "15.25"
    assert patched["market_value_cents"] == 305000
    assert patched["valuation_currency"] == "USD"
    assert patched["as_of"] == "2026-06-01T12:00:00Z"
    assert patched["created_at"] == holding["created_at"]
    patch_commit = _assert_new_commit(
        client, prev_head, expected_reason="Update holding note"
    )
    assert _has_patch(
        patch_commit, tables=HOLDING_TABLES, op="update", row_pk=holding["id"]
    )

    # Clear notes via explicit null and whitespace-only string.
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
            json={"notes": None},
        ).json()["notes"]
        is None
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
            json={"notes": "temporary"},
        ).json()["notes"]
        == "temporary"
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
            json={"notes": "   "},
        ).json()["notes"]
        is None
    )

    # PATCH errors: unknown extra fields -> 422; missing or mismatched account/holding -> 404.
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
            json={"notes": "x", "quantity": "99"},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{holding['id']}",
            json={"reason": "   "},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/{other_holding['id']}",
            json={"notes": "wrong account"},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            "/api/accounts/99999999/holdings/99999999",
            json={"notes": "missing"},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_one['id']}/holdings/99999999",
            json={"notes": "missing holding"},
        ).status_code
        == 404
    )


def test_archived_account_blocks_holding_and_snapshot_mutations_but_allows_reads(
    client: httpx.Client,
) -> None:
    asset_one = _create_asset(client, name=_next_tag("ArchAssetOne"))
    asset_two = _create_asset(client, name=_next_tag("ArchAssetTwo"))
    account = _create_account(
        client,
        name=_next_tag("ArchGuardAcct"),
        initial_holdings=[
            {
                "asset_id": asset_one["id"],
                "quantity": "100",
                "as_of": "2026-04-01T10:00:00Z",
            }
        ],
    )
    acct_id = account["id"]
    holding_id = account["holdings"][0]["id"]
    snap_id = client.get(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
    ).json()[0]["id"]

    assert (
        client.patch(
            f"/api/accounts/{acct_id}", json={"status": "archived"}
        ).status_code
        == 200
    )

    # Reads succeed on archived account.
    assert client.get(f"/api/accounts/{acct_id}").status_code == 200
    snaps_resp = client.get(f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots")
    assert snaps_resp.status_code == 200
    assert len(snaps_resp.json()) == 1

    # All holding and snapshot mutations return 409 without recording commits.
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/accounts/{acct_id}/holdings",
            json={"asset_id": asset_two["id"], "quantity": "5"},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/accounts/{acct_id}/holdings/{holding_id}",
            json={"notes": "blocked"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": "200", "as_of": "2026-04-02T10:00:00Z"},
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots/{snap_id}"
        ).status_code
        == 409
    )
    assert _head_commit_id(client) == prev_head

    # Snapshot still exists and holding unchanged.
    assert (
        len(
            client.get(
                f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
            ).json()
        )
        == 1
    )

    # Unarchiving re-enables mutations.
    assert (
        client.patch(f"/api/accounts/{acct_id}", json={"status": "active"}).status_code
        == 200
    )
    post_reopen = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={"quantity": "150", "as_of": "2026-04-02T10:00:00Z"},
    )
    assert post_reopen.status_code == 201


# ---------------------------------------------------------------------------
# Snapshots recomputation, backdating, tie-breaking, delete rollback, filtering
# ---------------------------------------------------------------------------


def test_snapshots_recomputation_backdating_tiebreaking_and_delete_rollback(
    client: httpx.Client,
) -> None:
    asset = _create_asset(client, name=_next_tag("SnapAsset"))
    account = _create_account(
        client,
        name=_next_tag("SnapAcct"),
        initial_holdings=[
            {
                "asset_id": asset["id"],
                "quantity": "10.50",
                "market_value_cents": 105000,
                "valuation_currency": "USD",
                "as_of": "2026-06-02T12:00:00Z",
                "note": "Initial S1",
            }
        ],
    )
    acct_id = account["id"]
    holding_id = account["holdings"][0]["id"]
    snap_s1 = client.get(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
    ).json()[0]

    def _current_holding() -> dict[str, Any]:
        acct = client.get(f"/api/accounts/{acct_id}").json()
        return next(h for h in acct["holdings"] if h["id"] == holding_id)

    # 1. Backdated older snapshot S0 enters history without overwriting newer S1.
    prev_head = _head_commit_id(client)
    s0_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={
            "quantity": "5.00",
            "market_value_cents": 50000,
            "as_of": "2026-06-01T12:00:00Z",
            "note": "  Backdated S0  ",
            "reason": "Record historical S0",
        },
    )
    assert s0_resp.status_code == 201
    snap_s0 = s0_resp.json()
    _assert_snapshot_shape(snap_s0)
    assert snap_s0["quantity"] == "5"
    assert snap_s0["market_value_cents"] == 50000
    assert snap_s0["valuation_currency"] == "USD"
    assert snap_s0["note"] == "Backdated S0"

    s0_commit = _assert_new_commit(
        client, prev_head, expected_reason="Record historical S0"
    )
    assert _has_patch(
        s0_commit, tables=SNAPSHOT_TABLES, op="insert", row_pk=snap_s0["id"]
    )
    assert not _has_patch(
        s0_commit, tables=HOLDING_TABLES, op="update", row_pk=holding_id
    )

    h = _current_holding()
    assert h["quantity"] == "10.5"
    assert h["market_value_cents"] == 105000
    assert h["valuation_currency"] == "USD"
    assert h["as_of"] == "2026-06-02T12:00:00Z"

    # 2. Newer snapshot S2 without valuation clears parent holding's cached valuation.
    prev_head = _head_commit_id(client)
    s2_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={
            "quantity": "20",
            "as_of": "2026-06-03T12:00:00Z",
            "reason": "Record unvalued S2",
        },
    )
    assert s2_resp.status_code == 201
    snap_s2 = s2_resp.json()
    s2_commit = _assert_new_commit(
        client, prev_head, expected_reason="Record unvalued S2"
    )
    assert _has_patch(
        s2_commit, tables=SNAPSHOT_TABLES, op="insert", row_pk=snap_s2["id"]
    )
    assert _has_patch(s2_commit, tables=HOLDING_TABLES, op="update", row_pk=holding_id)

    h = _current_holding()
    assert h["quantity"] == "20"
    assert h["market_value_cents"] is None
    assert h["valuation_currency"] is None
    assert h["as_of"] == "2026-06-03T12:00:00Z"

    # 3. Same-timestamp snapshot S3 wins tie-break by id DESC and updates parent holding.
    s3_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={
            "quantity": "25.250",
            "market_value_cents": 252500,
            "valuation_currency": "EUR",
            "as_of": "2026-06-03T12:00:00Z",
        },
    )
    assert s3_resp.status_code == 201
    snap_s3 = s3_resp.json()
    assert snap_s3["id"] > snap_s2["id"]

    h = _current_holding()
    assert h["quantity"] == "25.25"
    assert h["market_value_cents"] == 252500
    assert h["valuation_currency"] == "EUR"
    assert h["as_of"] == "2026-06-03T12:00:00Z"

    snaps = client.get(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots"
    ).json()
    assert [s["id"] for s in snaps] == [
        snap_s3["id"],
        snap_s2["id"],
        snap_s1["id"],
        snap_s0["id"],
    ]

    # 4. Deleting a non-latest snapshot S1 leaves parent holding pointing to S3.
    prev_head = _head_commit_id(client)
    del_s1 = client.delete(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots/{snap_s1['id']}",
        params={"reason": "  Remove superseded middle snapshot  "},
    )
    assert del_s1.status_code == 204
    assert del_s1.content == b""
    del_s1_commit = _assert_new_commit(
        client,
        prev_head,
        expected_reason="Remove superseded middle snapshot",
    )
    assert _has_patch(
        del_s1_commit, tables=SNAPSHOT_TABLES, op="delete", row_pk=snap_s1["id"]
    )

    h = _current_holding()
    assert h["quantity"] == "25.25"
    assert h["market_value_cents"] == 252500
    assert h["valuation_currency"] == "EUR"
    assert h["as_of"] == "2026-06-03T12:00:00Z"

    # 5. Deleting latest tie-breaker S3 (omitted reason) rolls back holding to S2.
    prev_head = _head_commit_id(client)
    del_s3 = client.delete(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots/{snap_s3['id']}"
    )
    assert del_s3.status_code == 204
    assert del_s3.content == b""
    del_s3_commit = _assert_new_commit(client, prev_head)
    assert _has_patch(
        del_s3_commit, tables=SNAPSHOT_TABLES, op="delete", row_pk=snap_s3["id"]
    )
    assert _has_patch(
        del_s3_commit, tables=HOLDING_TABLES, op="update", row_pk=holding_id
    )

    h = _current_holding()
    assert h["quantity"] == "20"
    assert h["market_value_cents"] is None
    assert h["valuation_currency"] is None
    assert h["as_of"] == "2026-06-03T12:00:00Z"

    # 6. Deleting S2 rolls back holding to S0.
    assert (
        client.delete(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots/{snap_s2['id']}"
        ).status_code
        == 204
    )
    h = _current_holding()
    assert h["quantity"] == "5"
    assert h["market_value_cents"] == 50000
    assert h["valuation_currency"] == "USD"
    assert h["as_of"] == "2026-06-01T12:00:00Z"

    # 7. Deleting the LAST remaining snapshot S0 resets holding to quantity="0" & nulls.
    prev_head = _head_commit_id(client)
    del_s0 = client.delete(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots/{snap_s0['id']}",
        params={"reason": "Clear last snapshot"},
    )
    assert del_s0.status_code == 204
    del_s0_commit = _assert_new_commit(
        client, prev_head, expected_reason="Clear last snapshot"
    )
    assert _has_patch(
        del_s0_commit, tables=SNAPSHOT_TABLES, op="delete", row_pk=snap_s0["id"]
    )
    assert _has_patch(
        del_s0_commit, tables=HOLDING_TABLES, op="update", row_pk=holding_id
    )

    h = _current_holding()
    assert h["quantity"] == "0"
    assert h["market_value_cents"] is None
    assert h["valuation_currency"] is None
    assert h["as_of"] is None
    assert (
        client.get(f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots").json()
        == []
    )

    # 8. Posting a new snapshot after reset populates holding again.
    s4_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={
            "quantity": "3.5",
            "market_value_cents": 35000,
            "as_of": "2026-06-04T12:00:00Z",
        },
    )
    assert s4_resp.status_code == 201
    h = _current_holding()
    assert h["quantity"] == "3.5"
    assert h["market_value_cents"] == 35000
    assert h["valuation_currency"] == "USD"
    assert h["as_of"] == "2026-06-04T12:00:00Z"


def test_snapshots_query_filtering_limit_and_error_cases(client: httpx.Client) -> None:
    asset_a = _create_asset(client, name=_next_tag("FilterAssetA"))
    asset_b = _create_asset(client, name=_next_tag("FilterAssetB"))
    acct_one = _create_account(
        client,
        name=_next_tag("FilterAcctOne"),
        initial_holdings=[
            {
                "asset_id": asset_a["id"],
                "quantity": "1",
                "as_of": "2026-01-01T08:00:00Z",
            },
            {
                "asset_id": asset_b["id"],
                "quantity": "9",
                "as_of": "2026-01-01T08:00:00Z",
            },
        ],
    )
    acct_two = _create_account(
        client,
        name=_next_tag("FilterAcctTwo"),
        initial_holdings=[
            {
                "asset_id": asset_a["id"],
                "quantity": "8",
                "as_of": "2026-01-01T08:00:00Z",
            },
        ],
    )

    h_by_asset = {h["asset"]["id"]: h["id"] for h in acct_one["holdings"]}
    hid_a = h_by_asset[asset_a["id"]]
    hid_b = h_by_asset[asset_b["id"]]
    acct2_hid = acct_two["holdings"][0]["id"]

    snap_ids: list[int] = [
        client.get(f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots").json()[
            0
        ]["id"]
    ]
    for day, qty in (("02", "2"), ("03", "3"), ("04", "4")):
        r = client.post(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
            json={"quantity": qty, "as_of": f"2026-01-{day}T08:00:00Z"},
        )
        assert r.status_code == 201
        snap_ids.append(r.json()["id"])

    # Inclusive start/end with timezone offsets and microseconds truncation.
    range_resp = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        params={
            "start": "2026-01-02T00:00:00-08:00",
            "end": "2026-01-03T10:00:00.999999+02:00",
        },
    )
    assert range_resp.status_code == 200
    assert [s["id"] for s in range_resp.json()] == [snap_ids[2], snap_ids[1]]

    # Exact point match start == end.
    point_resp = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        params={"start": "2026-01-02T08:00:00Z", "end": "2026-01-02T08:00:00Z"},
    )
    assert point_resp.status_code == 200
    assert [s["id"] for s in point_resp.json()] == [snap_ids[1]]

    # Limit bounds.
    lim1 = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        params={"limit": 1},
    )
    assert lim1.status_code == 200
    assert [s["id"] for s in lim1.json()] == [snap_ids[3]]

    lim2 = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        params={"limit": 2},
    )
    assert lim2.status_code == 200
    assert [s["id"] for s in lim2.json()] == [snap_ids[3], snap_ids[2]]

    lim500 = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        params={"limit": 500},
    )
    assert lim500.status_code == 200
    assert len(lim500.json()) == 4

    # Invalid query params -> 422.
    invalid_queries: list[dict[str, Any]] = [
        {"limit": 0},
        {"limit": -1},
        {"limit": 501},
        {"start": "2026-01-02T08:00:00"},
        {"start": "2026-01-02"},
        {"start": "not-a-time"},
        {"end": "2026-01-02T08:00:00"},
        {"end": "2026-01-02"},
        {"start": "9999-12-31T23:59:59-08:00"},
        {"start": "0001-01-01T00:00:00+08:00"},
        {"end": "9999-12-31T23:59:59-08:00"},
        {"end": "0001-01-01T00:00:00+08:00"},
        {"start": "2026-01-04T08:00:00Z", "end": "2026-01-02T08:00:00Z"},
        # Cross-timezone start (13:00Z) > end (12:00Z)
        {"start": "2026-01-02T05:00:00-08:00", "end": "2026-01-02T12:00:00Z"},
    ]
    for params in invalid_queries:
        bad = client.get(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
            params=params,
        )
        assert bad.status_code == 422, f"Expected 422 for query {params!r}"

    # Mismatched account/holding/snapshot IDs -> 404 across GET, POST, DELETE.
    other_holding_snap_id = client.get(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_b}/snapshots"
    ).json()[0]["id"]
    other_acct_snap_id = client.get(
        f"/api/accounts/{acct_two['id']}/holdings/{acct2_hid}/snapshots"
    ).json()[0]["id"]

    assert (
        client.get(
            f"/api/accounts/{acct_two['id']}/holdings/{hid_a}/snapshots"
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/accounts/{acct_one['id']}/holdings/99999999/snapshots"
        ).status_code
        == 404
    )
    assert (
        client.get("/api/accounts/99999999/holdings/99999999/snapshots").status_code
        == 404
    )

    assert (
        client.post(
            f"/api/accounts/{acct_two['id']}/holdings/{hid_a}/snapshots",
            json={"quantity": "5"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/accounts/{acct_one['id']}/holdings/99999999/snapshots",
            json={"quantity": "5"},
        ).status_code
        == 404
    )

    prev_head = _head_commit_id(client)
    # Snapshot belongs to another holding in same account
    assert (
        client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/{other_holding_snap_id}"
        ).status_code
        == 404
    )
    # Snapshot belongs to another account
    assert (
        client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/{other_acct_snap_id}"
        ).status_code
        == 404
    )
    # Wrong account for valid holding + snapshot
    assert (
        client.delete(
            f"/api/accounts/{acct_two['id']}/holdings/{hid_a}/snapshots/{snap_ids[0]}"
        ).status_code
        == 404
    )
    # Missing snapshot
    assert (
        client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/99999999"
        ).status_code
        == 404
    )

    # DELETE snapshot invalid reason query params -> 422 (and does not delete!).
    for bad_reason in ("", "   ", "R" * 201):
        bad_del = client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/{snap_ids[0]}",
            params={"reason": bad_reason},
        )
        assert bad_del.status_code == 422, (
            f"Expected 422 for DELETE reason={bad_reason!r}"
        )

    # POST snapshot validation errors -> 422 (note > 500, extra fields, blank reason).
    for payload in (
        {"quantity": "1", "note": "N" * 501},
        {"quantity": "1", "source": "plaid"},
        {"quantity": "1", "reason": "   "},
        {"quantity": "1", "reason": "R" * 201},
    ):
        bad_post = client.post(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
            json=payload,
        )
        assert bad_post.status_code == 422, (
            f"Expected 422 for POST snapshot {payload!r}"
        )

    assert _head_commit_id(client) == prev_head

    # Max note length 500 succeeds.
    ok_note = client.post(
        f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots",
        json={"quantity": "5", "as_of": "2026-01-05T08:00:00Z", "note": "N" * 500},
    )
    assert ok_note.status_code == 201
    assert ok_note.json()["note"] == "N" * 500

    # Deleting already-deleted snapshot returns 404.
    del_id = ok_note.json()["id"]
    assert (
        client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/{del_id}"
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"/api/accounts/{acct_one['id']}/holdings/{hid_a}/snapshots/{del_id}"
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# Cross-cutting value contracts: quantity, valuation coupling, and timestamps
# ---------------------------------------------------------------------------


def test_quantity_decimal_canonicalization_and_validation(client: httpx.Client) -> None:
    asset = _create_asset(client, name=_next_tag("QtyAsset"))
    account = _create_account(
        client,
        name=_next_tag("QtyAcct"),
        initial_holdings=[
            {"asset_id": asset["id"], "quantity": "0", "as_of": "2026-01-01T00:00:00Z"}
        ],
    )
    acct_id = account["id"]
    holding_id = account["holdings"][0]["id"]

    canonical_cases: list[tuple[str, str]] = [
        ("0.0000001", "0.0000001"),
        ("0.00000010", "0.0000001"),
        ("0.000000000000000001", "0.000000000000000001"),
        ("1e-7", "0.0000001"),
        ("1E-18", "0.000000000000000001"),
        ("1.5e3", "1500"),
        ("5420.50", "5420.5"),
        ("-450.00", "-450"),
        ("-0.00", "0"),
        ("-0", "0"),
        ("0.0000", "0"),
        ("00042.500", "42.5"),
        (
            "12345678901234567890.123456789012345678",
            "12345678901234567890.123456789012345678",
        ),
        ("9" * 38, "9" * 38),
    ]

    for idx, (raw_qty, expected_qty) in enumerate(canonical_cases, start=1):
        as_of = f"2026-02-{idx:02d}T00:00:00Z"
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": raw_qty, "as_of": as_of},
        )
        assert resp.status_code == 201, f"Failed for quantity={raw_qty!r}: {resp.text}"
        snap = resp.json()
        assert snap["quantity"] == expected_qty
        acct_after = client.get(f"/api/accounts/{acct_id}").json()
        assert acct_after["holdings"][0]["quantity"] == expected_qty

    invalid_quantities: list[Any] = [
        100,
        100.5,
        True,
        False,
        None,
        "",
        "   ",
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "inf",
        "-inf",
        "abc",
        "1,000.00",
        "$100",
        "0.0000000000000000001",  # 19 fractional digits
        "1e-19",  # 19 fractional digits
        "1" * 39,  # 39 total significant digits
        "123456789012345678901.123456789012345678",  # 39 total significant digits
    ]
    prev_head = _head_commit_id(client)
    for bad_qty in invalid_quantities:
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": bad_qty, "as_of": "2026-03-01T00:00:00Z"},
        )
        assert resp.status_code == 422, (
            f"Expected 422 for snapshot quantity={bad_qty!r}"
        )
    assert _head_commit_id(client) == prev_head

    # Verify quantity validation also enforced on POST /holdings and POST /accounts.
    other_asset = _create_asset(client, name=_next_tag("QtyAssetTwo"))
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/accounts/{acct_id}/holdings",
            json={"asset_id": other_asset["id"], "quantity": 12.5},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/accounts",
            json={
                "name": _next_tag("BadInitQty"),
                "initial_holdings": [
                    {"asset_id": other_asset["id"], "quantity": "1e-19"}
                ],
            },
        ).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head


def test_valuation_coupling_and_validation(client: httpx.Client) -> None:
    asset = _create_asset(client, name=_next_tag("ValAsset"))
    account = _create_account(
        client,
        name=_next_tag("ValAcct"),
        initial_holdings=[
            {"asset_id": asset["id"], "quantity": "1", "as_of": "2026-01-01T00:00:00Z"}
        ],
    )
    acct_id = account["id"]
    holding_id = account["holdings"][0]["id"]

    valid_cases: list[tuple[dict[str, Any], int | None, str | None]] = [
        ({}, None, None),
        ({"market_value_cents": None, "valuation_currency": None}, None, None),
        ({"market_value_cents": 125000}, 125000, "USD"),
        ({"market_value_cents": 0}, 0, "USD"),
        ({"market_value_cents": 0, "valuation_currency": None}, 0, "USD"),
        ({"market_value_cents": -45000, "valuation_currency": None}, -45000, "USD"),
        ({"market_value_cents": 8800, "valuation_currency": " eur "}, 8800, "EUR"),
        ({"market_value_cents": 0, "valuation_currency": "cad"}, 0, "CAD"),
    ]
    for idx, (extra, expected_cents, expected_curr) in enumerate(valid_cases, start=1):
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": "1", "as_of": f"2026-04-{idx:02d}T00:00:00Z", **extra},
        )
        assert resp.status_code == 201, f"Failed for valuation {extra!r}: {resp.text}"
        snap = resp.json()
        assert snap["market_value_cents"] == expected_cents
        assert snap["valuation_currency"] == expected_curr

    invalid_cases: list[dict[str, Any]] = [
        {"valuation_currency": "USD"},
        {"market_value_cents": None, "valuation_currency": "USD"},
        {"market_value_cents": None, "valuation_currency": "EUR"},
        {"market_value_cents": 100.5},
        {"market_value_cents": 100.0},
        {"market_value_cents": True},
        {"market_value_cents": False},
        {"market_value_cents": 100, "valuation_currency": "US"},
        {"market_value_cents": 100, "valuation_currency": "USDT"},
        {"market_value_cents": 100, "valuation_currency": "123"},
        {"market_value_cents": 100, "valuation_currency": "U$D"},
    ]
    prev_head = _head_commit_id(client)
    for bad in invalid_cases:
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": "1", "as_of": "2026-05-01T00:00:00Z", **bad},
        )
        assert resp.status_code == 422, f"Expected 422 for snapshot valuation {bad!r}"
    assert _head_commit_id(client) == prev_head

    # Verify valuation coupling also enforced on POST /holdings and initial_holdings.
    other_asset = _create_asset(client, name=_next_tag("ValAssetTwo"))
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/accounts/{acct_id}/holdings",
            json={
                "asset_id": other_asset["id"],
                "quantity": "1",
                "valuation_currency": "USD",
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/accounts",
            json={
                "name": _next_tag("BadInitVal"),
                "initial_holdings": [
                    {
                        "asset_id": other_asset["id"],
                        "quantity": "1",
                        "market_value_cents": True,
                    }
                ],
            },
        ).status_code
        == 422
    )
    assert _head_commit_id(client) == prev_head


def test_timestamp_normalization_and_validation(client: httpx.Client) -> None:
    asset = _create_asset(client, name=_next_tag("TsAsset"))
    account = _create_account(
        client,
        name=_next_tag("TsAcct"),
        initial_holdings=[
            {
                "asset_id": asset["id"],
                "quantity": "1",
                "as_of": "2026-12-16T08:00:00Z",
            }
        ],
    )
    acct_id = account["id"]
    holding_id = account["holdings"][0]["id"]

    normalization_cases: list[tuple[str, str]] = [
        ("2026-12-16T08:00:00Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T00:00:00-08:00", "2026-12-16T08:00:00Z"),
        ("2026-12-17T01:30:45+02:00", "2026-12-16T23:30:45Z"),
        ("2026-12-16T08:00:00.999999Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T00:00:00.876543-08:00", "2026-12-16T08:00:00Z"),
    ]
    for raw_ts, expected_ts in normalization_cases:
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": "1", "as_of": raw_ts},
        )
        assert resp.status_code == 201, f"Failed for as_of={raw_ts!r}: {resp.text}"
        assert resp.json()["as_of"] == expected_ts

    # Omitted and explicit null as_of default to valid UTC ISO-8601 Z timestamps.
    omitted_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={"quantity": "2"},
    )
    assert omitted_resp.status_code == 201
    _assert_utc_timestamp(omitted_resp.json()["as_of"])

    null_resp = client.post(
        f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
        json={"quantity": "3", "as_of": None},
    )
    assert null_resp.status_code == 201
    _assert_utc_timestamp(null_resp.json()["as_of"])

    # Invalid timestamps rejected with 422 across endpoints.
    invalid_timestamps = [
        "2026-12-16T08:00:00",  # naive
        "2026-12-16",  # date-only
        "",
        "   ",
        "not-a-timestamp",
        "2026-02-30T00:00:00Z",
        "9999-12-31T23:59:59-08:00",  # UTC overflow
        "0001-01-01T00:00:00+08:00",  # UTC underflow
    ]
    prev_head = _head_commit_id(client)
    for bad_ts in invalid_timestamps:
        resp = client.post(
            f"/api/accounts/{acct_id}/holdings/{holding_id}/snapshots",
            json={"quantity": "1", "as_of": bad_ts},
        )
        assert resp.status_code == 422, f"Expected 422 for snapshot as_of={bad_ts!r}"
    assert _head_commit_id(client) == prev_head

    other_asset = _create_asset(client, name=_next_tag("TsAssetTwo"))
    prev_head = _head_commit_id(client)
    for bad_ts in (
        "2026-12-16T08:00:00",
        "9999-12-31T23:59:59-08:00",
        "0001-01-01T00:00:00+08:00",
    ):
        assert (
            client.post(
                f"/api/accounts/{acct_id}/holdings",
                json={
                    "asset_id": other_asset["id"],
                    "quantity": "1",
                    "as_of": bad_ts,
                },
            ).status_code
            == 422
        )
    for bad_ts in (
        "2026-12-16",
        "9999-12-31T23:59:59-08:00",
        "0001-01-01T00:00:00+08:00",
    ):
        assert (
            client.post(
                "/api/accounts",
                json={
                    "name": _next_tag("BadInitTs"),
                    "initial_holdings": [
                        {
                            "asset_id": other_asset["id"],
                            "quantity": "1",
                            "as_of": bad_ts,
                        }
                    ],
                },
            ).status_code
            == 422
        )
    assert _head_commit_id(client) == prev_head
