"""Black-box acceptance tests for base_asset_id setting and Asset Conversion Rates API."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, TypeGuard

import httpx
import pytest

from .conftest import LiveStack, run_live_stack

ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

SETTING_KEYS = {"key", "value"}
ASSET_RATE_KEYS = {
    "id",
    "asset_id",
    "quote_asset_id",
    "rate",
    "as_of",
    "source",
    "note",
    "created_at",
}
EFFECTIVE_ASSET_RATE_KEYS = {
    "asset_id",
    "quote_asset_id",
    "rate",
    "as_of",
    "source",
    "is_identity",
}

SETTING_TABLES = {"app_setting"}
ASSET_RATE_TABLES = {"asset_rate"}

_COUNTER = itertools.count(1)


def _next_tag(prefix: str) -> str:
    return f"{prefix}-{next(_COUNTER):04d}"


def _next_symbol(prefix: str) -> str:
    return f"{prefix}{next(_COUNTER):04d}"


def _is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _assert_utc_timestamp(value: object) -> None:
    assert isinstance(value, str), f"Expected UTC ISO string, got {value!r}"
    assert ISO_UTC_RE.match(value), (
        f"Timestamp {value!r} does not match YYYY-MM-DDTHH:MM:SSZ"
    )
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None


def _assert_canonical_rate(value: object) -> None:
    assert isinstance(value, str), f"Expected rate string, got {value!r}"
    assert "e" not in value.lower(), f"Scientific notation not allowed: {value!r}"
    assert not value.startswith("-"), f"Negative rate not allowed: {value!r}"
    dec = Decimal(value)
    assert dec.is_finite()
    assert dec >= 0
    if dec == 0:
        assert value == "0", f"Zero rate must be canonical '0', got {value!r}"
    elif "." in value:
        assert not value.endswith("0"), f"Trailing fractional zero in rate: {value!r}"


def _assert_setting_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == SETTING_KEYS
    assert isinstance(data["key"], str) and data["key"].strip() != ""
    assert isinstance(data["value"], str)


def _assert_asset_rate_shape(
    data: dict[str, Any],
    *,
    expected_source: str | None = None,
) -> None:
    assert set(data.keys()) == ASSET_RATE_KEYS
    assert _is_strict_int(data["id"])
    assert _is_strict_int(data["asset_id"])
    assert _is_strict_int(data["quote_asset_id"])
    assert data["asset_id"] != data["quote_asset_id"]
    _assert_canonical_rate(data["rate"])
    _assert_utc_timestamp(data["as_of"])
    assert isinstance(data["source"], str) and data["source"] != ""
    if expected_source is not None:
        assert data["source"] == expected_source
    assert data["note"] is None or (
        isinstance(data["note"], str) and data["note"] != ""
    )
    _assert_utc_timestamp(data["created_at"])


def _assert_effective_asset_rate_shape(data: dict[str, Any]) -> None:
    assert set(data.keys()) == EFFECTIVE_ASSET_RATE_KEYS
    assert _is_strict_int(data["asset_id"])
    assert _is_strict_int(data["quote_asset_id"])
    assert isinstance(data["is_identity"], bool)
    if data["is_identity"]:
        assert data["asset_id"] == data["quote_asset_id"]
        assert data["rate"] == "1"
        assert data["as_of"] is None
        assert data["source"] == "identity"
    else:
        assert data["asset_id"] != data["quote_asset_id"]
        if data["rate"] is None:
            assert data["as_of"] is None
            assert data["source"] is None
        else:
            _assert_canonical_rate(data["rate"])
            _assert_utc_timestamp(data["as_of"])
            assert isinstance(data["source"], str)
            assert data["source"] != "" and data["source"] != "identity"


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
) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name if name is not None else _next_tag("Asset")}
    if symbol is not None:
        body["symbol"] = symbol
    resp = client.post("/api/assets", json=body)
    assert resp.status_code == 201, resp.text
    asset = resp.json()
    assert isinstance(asset, dict)
    return asset


def _set_base_asset(
    client: httpx.Client,
    asset_id: int,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"value": str(asset_id)}
    if reason is not None:
        body["reason"] = reason
    resp = client.put("/api/settings/base_asset_id", json=body)
    assert resp.status_code == 200, resp.text
    setting = resp.json()
    assert isinstance(setting, dict)
    _assert_setting_shape(setting)
    assert setting == {"key": "base_asset_id", "value": str(asset_id)}
    return setting


def _create_rate(
    client: httpx.Client,
    asset_id: int,
    rate: str,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {"rate": rate, **extra}
    resp = client.post(f"/api/assets/{asset_id}/rates", json=body)
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert isinstance(created, dict)
    _assert_asset_rate_shape(created, expected_source="manual")
    return created


@pytest.fixture(scope="module")
def unset_base_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """Isolated empty-seeded stack where base_asset_id is never configured."""
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-asset-rates-unset.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def unset_client(unset_base_stack: LiveStack) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=unset_base_stack.app_url, timeout=10.0) as http_client:
        yield http_client


@pytest.fixture(scope="module")
def mutable_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """Isolated empty-seeded stack dedicated to mutating settings and rate tests."""
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-asset-rates.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def client(mutable_stack: LiveStack) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=mutable_stack.app_url, timeout=10.0) as http_client:
        yield http_client


# ---------------------------------------------------------------------------
# Seed profile tests (strictly read-only on empty_live_stack and live_stack)
# ---------------------------------------------------------------------------


def test_empty_seed_profile_has_no_settings_and_rejects_default_latest_rates(
    empty_live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=empty_live_stack.app_url, timeout=10.0) as empty_client:
        settings_resp = empty_client.get("/api/settings")
        assert settings_resp.status_code == 200
        assert settings_resp.json() == []

        assets_resp = empty_client.get("/api/assets")
        assert assets_resp.status_code == 200
        assert assets_resp.json() == []

        # Without base_asset_id configured, omitting quote_asset_id returns 422.
        latest_default = empty_client.get("/api/asset-rates/latest")
        assert latest_default.status_code == 422

        # Explicit nonexistent quote_asset_id returns 404.
        latest_missing = empty_client.get(
            "/api/asset-rates/latest", params={"quote_asset_id": 1}
        )
        assert latest_missing.status_code == 404


def test_realistic_seed_settings_historical_rates_and_latest_point_in_time(
    live_stack: LiveStack,
) -> None:
    with httpx.Client(base_url=live_stack.app_url, timeout=10.0) as seed_client:
        health = seed_client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["head_commit_id"] == 1
        assert health["commit_count"] == 1

        commits = seed_client.get("/api/history/commits", params={"limit": 10}).json()
        assert len(commits) == 1
        seed_commit = commits[0]
        assert seed_commit["id"] == 1
        assert seed_commit["parent_id"] is None
        assert _has_patch(
            seed_commit, tables=SETTING_TABLES, op="insert", row_pk="base_asset_id"
        )
        rate_insert_patches = [
            p
            for p in seed_commit["patches"]
            if p["table_name"] in ASSET_RATE_TABLES and p["op"] == "insert"
        ]
        assert len(rate_insert_patches) == 4

        assets_resp = seed_client.get("/api/assets")
        assert assets_resp.status_code == 200
        assets = assets_resp.json()
        assert len(assets) >= 4

        usd = next(a for a in assets if a["symbol"] == "USD")
        assert usd["name"] == "US Dollar"
        eur = next(a for a in assets if a["symbol"] == "EUR")
        assert eur["name"] == "Euro"
        vti = next(a for a in assets if a["symbol"] == "VTI")
        home = next(a for a in assets if a["symbol"] is None)
        assert "123 Main St" in home["name"]

        # Settings: timezone + base_asset_id pointing to US Dollar, no legacy currency.
        settings_resp = seed_client.get("/api/settings")
        assert settings_resp.status_code == 200
        settings = settings_resp.json()
        for item in settings:
            _assert_setting_shape(item)
        by_key = {item["key"]: item["value"] for item in settings}
        assert len(by_key) == len(settings)
        assert "currency" not in by_key
        assert set(by_key.keys()) == {"timezone", "base_asset_id"}
        assert by_key["timezone"] != ""
        assert by_key["base_asset_id"] == str(usd["id"])

        # Historical asset_rate rows per asset.
        usd_rates_resp = seed_client.get(f"/api/assets/{usd['id']}/rates")
        assert usd_rates_resp.status_code == 200
        assert usd_rates_resp.json() == []

        eur_rates_resp = seed_client.get(f"/api/assets/{eur['id']}/rates")
        assert eur_rates_resp.status_code == 200
        assert eur_rates_resp.json() == []

        vti_rates_resp = seed_client.get(f"/api/assets/{vti['id']}/rates")
        assert vti_rates_resp.status_code == 200
        vti_rates = vti_rates_resp.json()
        assert len(vti_rates) == 2
        for row in vti_rates:
            _assert_asset_rate_shape(row)
            assert row["asset_id"] == vti["id"]
            assert row["quote_asset_id"] == usd["id"]
        assert vti_rates[0]["rate"] == "295"
        assert vti_rates[0]["as_of"] == "2026-12-15T12:00:00Z"
        assert vti_rates[1]["rate"] == "285"
        assert vti_rates[1]["as_of"].startswith("2026-11-15T")

        home_rates_resp = seed_client.get(f"/api/assets/{home['id']}/rates")
        assert home_rates_resp.status_code == 200
        home_rates = home_rates_resp.json()
        assert len(home_rates) == 2
        for row in home_rates:
            _assert_asset_rate_shape(row)
            assert row["asset_id"] == home["id"]
            assert row["quote_asset_id"] == usd["id"]
        assert home_rates[0]["rate"] == "650000"
        assert home_rates[0]["as_of"] == "2026-12-15T12:00:00Z"
        assert home_rates[1]["rate"] == "640000"
        assert home_rates[1]["as_of"].startswith("2026-06-01T")

        # GET /api/asset-rates/latest (default quote = base_asset_id, no as_of).
        latest_resp = seed_client.get("/api/asset-rates/latest")
        assert latest_resp.status_code == 200
        latest = latest_resp.json()
        assert [e["asset_id"] for e in latest] == [a["id"] for a in assets]
        for entry in latest:
            _assert_effective_asset_rate_shape(entry)
            assert entry["quote_asset_id"] == usd["id"]

        latest_by_id = {e["asset_id"]: e for e in latest}
        assert latest_by_id[usd["id"]] == {
            "asset_id": usd["id"],
            "quote_asset_id": usd["id"],
            "rate": "1",
            "as_of": None,
            "source": "identity",
            "is_identity": True,
        }
        assert latest_by_id[eur["id"]] == {
            "asset_id": eur["id"],
            "quote_asset_id": usd["id"],
            "rate": None,
            "as_of": None,
            "source": None,
            "is_identity": False,
        }
        assert latest_by_id[vti["id"]] == {
            "asset_id": vti["id"],
            "quote_asset_id": usd["id"],
            "rate": "295",
            "as_of": "2026-12-15T12:00:00Z",
            "source": vti_rates[0]["source"],
            "is_identity": False,
        }
        assert latest_by_id[home["id"]] == {
            "asset_id": home["id"],
            "quote_asset_id": usd["id"],
            "rate": "650000",
            "as_of": "2026-12-15T12:00:00Z",
            "source": home_rates[0]["source"],
            "is_identity": False,
        }

        # Point-in-time resolution: as_of=2026-11-30T00:00:00Z -> earlier historical rates.
        nov_resp = seed_client.get(
            "/api/asset-rates/latest", params={"as_of": "2026-11-30T00:00:00Z"}
        )
        assert nov_resp.status_code == 200
        nov_entries = nov_resp.json()
        assert [e["asset_id"] for e in nov_entries] == [a["id"] for a in assets]
        for entry in nov_entries:
            _assert_effective_asset_rate_shape(entry)
        nov_by_id = {e["asset_id"]: e for e in nov_entries}
        assert nov_by_id[usd["id"]]["rate"] == "1"
        assert nov_by_id[usd["id"]]["is_identity"] is True
        assert nov_by_id[eur["id"]] == {
            "asset_id": eur["id"],
            "quote_asset_id": usd["id"],
            "rate": None,
            "as_of": None,
            "source": None,
            "is_identity": False,
        }
        assert nov_by_id[vti["id"]]["rate"] == "285"
        assert nov_by_id[vti["id"]]["as_of"] == vti_rates[1]["as_of"]
        assert nov_by_id[vti["id"]]["is_identity"] is False
        assert nov_by_id[home["id"]]["rate"] == "640000"
        assert nov_by_id[home["id"]]["as_of"] == home_rates[1]["as_of"]
        assert nov_by_id[home["id"]]["is_identity"] is False

        # Exact inclusive boundary check on VTI's earlier rate timestamp.
        exact_resp = seed_client.get(
            "/api/asset-rates/latest", params={"as_of": vti_rates[1]["as_of"]}
        )
        assert exact_resp.status_code == 200
        exact_by_id = {e["asset_id"]: e for e in exact_resp.json()}
        assert exact_by_id[vti["id"]]["rate"] == "285"
        assert exact_by_id[home["id"]]["rate"] == "640000"

        # Before any historical rate: non-base assets resolve to nulls, base asset stays identity.
        early_resp = seed_client.get(
            "/api/asset-rates/latest", params={"as_of": "2026-01-01T00:00:00Z"}
        )
        assert early_resp.status_code == 200
        early_entries = early_resp.json()
        for entry in early_entries:
            _assert_effective_asset_rate_shape(entry)
        early_by_id = {e["asset_id"]: e for e in early_entries}
        assert early_by_id[usd["id"]] == {
            "asset_id": usd["id"],
            "quote_asset_id": usd["id"],
            "rate": "1",
            "as_of": None,
            "source": "identity",
            "is_identity": True,
        }
        for non_base in (eur, vti, home):
            assert early_by_id[non_base["id"]] == {
                "asset_id": non_base["id"],
                "quote_asset_id": usd["id"],
                "rate": None,
                "as_of": None,
                "source": None,
                "is_identity": False,
            }


# ---------------------------------------------------------------------------
# base_asset_id and general settings API
# ---------------------------------------------------------------------------


def test_settings_base_asset_id_canonicalization_validation_and_noop_hygiene(
    client: httpx.Client,
) -> None:
    usd = _create_asset(client, name=_next_tag("BaseUSD"), symbol=_next_symbol("USD"))
    eur = _create_asset(client, name=_next_tag("BaseEUR"), symbol=_next_symbol("EUR"))

    # Initial set with whitespace + leading zeros canonicalizes and writes a ledger commit.
    prev_head = _head_commit_id(client)
    set_resp = client.put(
        "/api/settings/base_asset_id",
        json={
            "value": f"  00{usd['id']}  ",
            "reason": "Configure initial base asset",
        },
    )
    assert set_resp.status_code == 200
    assert set_resp.json() == {"key": "base_asset_id", "value": str(usd["id"])}
    set_commit = _assert_new_commit(
        client, prev_head, expected_reason="Configure initial base asset"
    )
    assert _has_patch(
        set_commit, tables=SETTING_TABLES, op="insert", row_pk="base_asset_id"
    )

    settings_by_key = {s["key"]: s["value"] for s in client.get("/api/settings").json()}
    assert settings_by_key["base_asset_id"] == str(usd["id"])

    # No-op PUT with exact canonical value OR leading-zero padded equivalent -> 200, no commit.
    prev_head = _head_commit_id(client)
    for noop_val in (str(usd["id"]), f" 000{usd['id']} "):
        noop_resp = client.put(
            "/api/settings/base_asset_id",
            json={"value": noop_val, "reason": "Idempotent base asset update"},
        )
        assert noop_resp.status_code == 200
        assert noop_resp.json() == {"key": "base_asset_id", "value": str(usd["id"])}
    assert _head_commit_id(client) == prev_head

    # Updating to a different asset canonicalizes and records an update commit + patch.
    prev_head = _head_commit_id(client)
    upd_resp = client.put(
        "/api/settings/base_asset_id",
        json={
            "value": f" 00{eur['id']} ",
            "reason": "Switch base asset to EUR",
        },
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json() == {"key": "base_asset_id", "value": str(eur["id"])}
    upd_commit = _assert_new_commit(
        client, prev_head, expected_reason="Switch base asset to EUR"
    )
    assert _has_patch(
        upd_commit, tables=SETTING_TABLES, op="update", row_pk="base_asset_id"
    )

    # Invalid syntax / non-positive / non-ASCII values -> 422, zero commits.
    prev_head = _head_commit_id(client)
    invalid_values: list[Any] = [
        "USD",
        "0",
        "00",
        "-1",
        "1.5",
        "+1",
        "1_0",
        "",
        "   ",
        "1a",
        "1e2",
        " 1 2 ",
        "١",
        1,
        True,
        None,
    ]
    for bad_val in invalid_values:
        resp = client.put("/api/settings/base_asset_id", json={"value": bad_val})
        assert resp.status_code == 422, (
            f"Expected 422 for PUT /api/settings/base_asset_id value={bad_val!r}"
        )

    # Unknown and out-of-int64 asset IDs -> 404, zero commits.
    for missing_id in (
        "99999999",
        "9223372036854775808",
        "999999999999999999999999",
        "000999999999999999999999999",
    ):
        resp = client.put("/api/settings/base_asset_id", json={"value": missing_id})
        assert resp.status_code == 404, (
            f"Expected 404 for PUT /api/settings/base_asset_id value={missing_id!r}"
        )

    assert _head_commit_id(client) == prev_head

    # Value remains unchanged after all rejected updates.
    after_by_key = {s["key"]: s["value"] for s in client.get("/api/settings").json()}
    assert after_by_key["base_asset_id"] == str(eur["id"])


def test_other_settings_noop_hygiene_and_empty_key_rejected(
    client: httpx.Client,
) -> None:
    # Blank/whitespace setting key returns 400 without recording a commit.
    prev_head = _head_commit_id(client)
    blank_key_resp = client.put(
        "/api/settings/%20%20%20", json={"value": "should-fail"}
    )
    assert blank_key_resp.status_code == 400
    assert _head_commit_id(client) == prev_head

    # Other settings (timezone) continue working with commit tracking and no-op hygiene.
    tz_set = client.put(
        "/api/settings/timezone",
        json={"value": "America/Los_Angeles", "reason": "Set timezone"},
    )
    assert tz_set.status_code == 200
    assert tz_set.json() == {"key": "timezone", "value": "America/Los_Angeles"}
    tz_commit = _assert_new_commit(client, prev_head, expected_reason="Set timezone")
    assert _has_patch(tz_commit, tables=SETTING_TABLES, op="insert", row_pk="timezone")

    prev_head = _head_commit_id(client)
    tz_noop = client.put(
        "/api/settings/timezone",
        json={"value": "America/Los_Angeles", "reason": "No-op timezone"},
    )
    assert tz_noop.status_code == 200
    assert tz_noop.json() == {"key": "timezone", "value": "America/Los_Angeles"}
    assert _head_commit_id(client) == prev_head

    tz_change = client.put(
        "/api/settings/timezone",
        json={"value": "UTC", "reason": "Switch timezone to UTC"},
    )
    assert tz_change.status_code == 200
    assert tz_change.json() == {"key": "timezone", "value": "UTC"}
    tz_upd_commit = _assert_new_commit(
        client, prev_head, expected_reason="Switch timezone to UTC"
    )
    assert _has_patch(
        tz_upd_commit, tables=SETTING_TABLES, op="update", row_pk="timezone"
    )


# ---------------------------------------------------------------------------
# Behavior when base_asset_id is unset (isolated stack)
# ---------------------------------------------------------------------------


def test_asset_rates_behavior_when_base_asset_id_is_unset(
    unset_client: httpx.Client,
) -> None:
    usd = _create_asset(
        unset_client, name=_next_tag("UnsetUSD"), symbol=_next_symbol("UUSD")
    )
    vti = _create_asset(
        unset_client, name=_next_tag("UnsetVTI"), symbol=_next_symbol("UVTI")
    )

    # Omitting quote_asset_id (or explicit null) fails with 422 when base_asset_id is unset.
    prev_head = _head_commit_id(unset_client)
    for payload in (
        {"rate": "295"},
        {"rate": "295", "quote_asset_id": None},
    ):
        resp = unset_client.post(f"/api/assets/{vti['id']}/rates", json=payload)
        assert resp.status_code == 422, (
            f"Expected 422 for unset base payload={payload!r}"
        )

    assert unset_client.get("/api/asset-rates/latest").status_code == 422
    assert _head_commit_id(unset_client) == prev_head

    # Explicit self-rate still rejected with 422 even when base_asset_id is unset.
    self_resp = unset_client.post(
        f"/api/assets/{vti['id']}/rates",
        json={"rate": "1", "quote_asset_id": vti["id"]},
    )
    assert self_resp.status_code == 422
    assert _head_commit_id(unset_client) == prev_head

    # Explicit quote_asset_id succeeds on both POST and GET /api/asset-rates/latest.
    created = _create_rate(
        unset_client,
        vti["id"],
        "295.50",
        quote_asset_id=usd["id"],
        as_of="2026-12-15T12:00:00Z",
    )
    assert created["asset_id"] == vti["id"]
    assert created["quote_asset_id"] == usd["id"]
    assert created["rate"] == "295.5"

    latest_resp = unset_client.get(
        "/api/asset-rates/latest", params={"quote_asset_id": usd["id"]}
    )
    assert latest_resp.status_code == 200
    entries = latest_resp.json()
    assets = unset_client.get("/api/assets").json()
    assert [e["asset_id"] for e in entries] == [a["id"] for a in assets]
    for entry in entries:
        _assert_effective_asset_rate_shape(entry)
    by_id = {e["asset_id"]: e for e in entries}
    assert by_id[usd["id"]]["is_identity"] is True
    assert by_id[usd["id"]]["rate"] == "1"
    assert by_id[vti["id"]]["is_identity"] is False
    assert by_id[vti["id"]]["rate"] == "295.5"
    assert by_id[vti["id"]]["as_of"] == "2026-12-15T12:00:00Z"


# ---------------------------------------------------------------------------
# POST /api/assets/{asset_id}/rates: defaults, explicit quote, validation
# ---------------------------------------------------------------------------


def test_post_asset_rates_defaults_explicit_quote_self_rate_and_ledger_history(
    client: httpx.Client,
) -> None:
    usd = _create_asset(client, name=_next_tag("PostUSD"), symbol=_next_symbol("PUSD"))
    eur = _create_asset(client, name=_next_tag("PostEUR"), symbol=_next_symbol("PEUR"))
    btc = _create_asset(client, name=_next_tag("PostBTC"), symbol=_next_symbol("PBTC"))
    _set_base_asset(client, usd["id"])

    # Default quote_asset_id, default as_of (server UTC now), default reason.
    prev_head = _head_commit_id(client)
    before = datetime.now(UTC).replace(microsecond=0)
    default_resp = client.post(
        f"/api/assets/{btc['id']}/rates",
        json={"rate": "95000.50"},
    )
    after = datetime.now(UTC)
    assert default_resp.status_code == 201, default_resp.text
    created = default_resp.json()
    _assert_asset_rate_shape(created, expected_source="manual")
    assert created["asset_id"] == btc["id"]
    assert created["quote_asset_id"] == usd["id"]
    assert created["rate"] == "95000.5"
    assert created["note"] is None
    assert before <= datetime.fromisoformat(created["as_of"]) <= after
    assert before <= datetime.fromisoformat(created["created_at"]) <= after

    commit = _assert_new_commit(client, prev_head, expected_reason="Record asset rate")
    assert _has_patch(
        commit, tables=ASSET_RATE_TABLES, op="insert", row_pk=created["id"]
    )

    # Explicit null quote_asset_id and as_of resolve defaults; blank note trims to null.
    prev_head = _head_commit_id(client)
    nulls_resp = client.post(
        f"/api/assets/{btc['id']}/rates",
        json={
            "rate": "96000",
            "quote_asset_id": None,
            "as_of": None,
            "note": "   \t  ",
            "reason": "  Spot price update  ",
        },
    )
    assert nulls_resp.status_code == 201, nulls_resp.text
    nulls_created = nulls_resp.json()
    _assert_asset_rate_shape(nulls_created, expected_source="manual")
    assert nulls_created["quote_asset_id"] == usd["id"]
    assert nulls_created["note"] is None
    _assert_new_commit(client, prev_head, expected_reason="Spot price update")

    # Explicit non-base quote_asset_id with trimmed note.
    explicit_resp = client.post(
        f"/api/assets/{btc['id']}/rates",
        json={
            "rate": "88000.2500",
            "quote_asset_id": eur["id"],
            "as_of": "2026-07-01T12:00:00Z",
            "note": "  EUR cross quote  ",
        },
    )
    assert explicit_resp.status_code == 201, explicit_resp.text
    explicit = explicit_resp.json()
    _assert_asset_rate_shape(explicit, expected_source="manual")
    assert explicit["asset_id"] == btc["id"]
    assert explicit["quote_asset_id"] == eur["id"]
    assert explicit["rate"] == "88000.25"
    assert explicit["as_of"] == "2026-07-01T12:00:00Z"
    assert explicit["note"] == "EUR cross quote"

    # Self-rate rejected with 422 (explicit, omitted base default, explicit null base default).
    prev_head = _head_commit_id(client)
    assert (
        client.post(
            f"/api/assets/{btc['id']}/rates",
            json={"rate": "1", "quote_asset_id": btc["id"]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/assets/{usd['id']}/rates",
            json={"rate": "1"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/assets/{usd['id']}/rates",
            json={"rate": "1", "quote_asset_id": None},
        ).status_code
        == 422
    )

    # Unknown and >int64 asset_id or quote_asset_id -> 404.
    for bad_asset_id in (99999999, 999999999999999999999999):
        assert (
            client.post(
                f"/api/assets/{bad_asset_id}/rates",
                json={"rate": "10", "quote_asset_id": usd["id"]},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/assets/{btc['id']}/rates",
                json={"rate": "10", "quote_asset_id": bad_asset_id},
            ).status_code
            == 404
        )
    assert _head_commit_id(client) == prev_head


def test_asset_rate_decimal_timestamp_note_reason_and_extra_field_validation(
    client: httpx.Client,
) -> None:
    usd = _create_asset(client, name=_next_tag("ValUSD"), symbol=_next_symbol("VUSD"))
    token = _create_asset(
        client, name=_next_tag("ValToken"), symbol=_next_symbol("VTOK")
    )
    _set_base_asset(client, usd["id"])

    canonical_cases: list[tuple[str, str]] = [
        ("0", "0"),
        ("0.00", "0"),
        ("0.0000", "0"),
        ("0.00000010", "0.0000001"),
        ("0.000000000000000001", "0.000000000000000001"),
        ("295.50", "295.5"),
        ("00042.500", "42.5"),
        (
            "12345678901234567890.123456789012345678",
            "12345678901234567890.123456789012345678",
        ),
        ("9" * 38, "9" * 38),
    ]
    for idx, (raw_rate, expected_rate) in enumerate(canonical_cases, start=1):
        resp = client.post(
            f"/api/assets/{token['id']}/rates",
            json={"rate": raw_rate, "as_of": f"2026-02-{idx:02d}T00:00:00Z"},
        )
        assert resp.status_code == 201, f"Failed for rate={raw_rate!r}: {resp.text}"
        created = resp.json()
        _assert_asset_rate_shape(created, expected_source="manual")
        assert created["rate"] == expected_rate

    invalid_rates: list[Any] = [
        "-1",
        "-0.01",
        "-0",
        "-0.00",
        "-0.000000000000000001",
        295,
        295.5,
        0,
        True,
        False,
        None,
        "1_000",
        "10_0.5",
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "inf",
        "-inf",
        "abc",
        "1,000.00",
        "$295",
        "",
        "   ",
        "0.0000000000000000001",  # 19 fractional digits
        "1.1234567890123456789",  # 19 fractional digits
        "1" * 39,  # 39 total digits
        "123456789012345678901.123456789012345678",  # 39 total digits
        "1" + "0" * 80,  # 81 raw chars
        "0" * 80 + "1",  # 81 raw chars
    ]
    prev_head = _head_commit_id(client)
    assert client.post(f"/api/assets/{token['id']}/rates", json={}).status_code == 422
    for bad_rate in invalid_rates:
        resp = client.post(
            f"/api/assets/{token['id']}/rates",
            json={"rate": bad_rate, "as_of": "2026-03-01T00:00:00Z"},
        )
        assert resp.status_code == 422, f"Expected 422 for rate={bad_rate!r}"
    assert _head_commit_id(client) == prev_head

    # Timezone-aware ISO-8601 timestamps normalize to UTC whole seconds.
    ts_cases: list[tuple[str, str]] = [
        ("2026-12-16T08:00:00Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T00:00:00-08:00", "2026-12-16T08:00:00Z"),
        ("2026-12-17T01:30:45+02:00", "2026-12-16T23:30:45Z"),
        ("2026-12-16T08:00:00.999999Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T00:00:00.876543-08:00", "2026-12-16T08:00:00Z"),
    ]
    for raw_ts, expected_ts in ts_cases:
        resp = client.post(
            f"/api/assets/{token['id']}/rates",
            json={"rate": "1", "as_of": raw_ts},
        )
        assert resp.status_code == 201, f"Failed for as_of={raw_ts!r}: {resp.text}"
        assert resp.json()["as_of"] == expected_ts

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
            f"/api/assets/{token['id']}/rates",
            json={"rate": "1", "as_of": bad_ts},
        )
        assert resp.status_code == 422, f"Expected 422 for as_of={bad_ts!r}"

    # Invalid note, reason, and extra unknown fields -> 422.
    invalid_payloads: list[dict[str, Any]] = [
        {"rate": "1", "note": "N" * 501},
        {"rate": "1", "reason": ""},
        {"rate": "1", "reason": "   "},
        {"rate": "1", "reason": "R" * 201},
        {"rate": "1", "source": "plaid"},
        {"rate": "1", "unknown_field": True},
    ]
    for payload in invalid_payloads:
        resp = client.post(f"/api/assets/{token['id']}/rates", json=payload)
        assert resp.status_code == 422, f"Expected 422 for payload={payload!r}"
    assert _head_commit_id(client) == prev_head

    # Exact max boundary lengths for note (500) and reason (200) succeed.
    prev_head = _head_commit_id(client)
    max_resp = client.post(
        f"/api/assets/{token['id']}/rates",
        json={
            "rate": "1",
            "as_of": "2026-12-20T00:00:00Z",
            "note": "N" * 500,
            "reason": "R" * 200,
        },
    )
    assert max_resp.status_code == 201
    assert max_resp.json()["note"] == "N" * 500
    _assert_new_commit(client, prev_head, expected_reason="R" * 200)

    # Empty string note normalizes to null.
    empty_note_resp = client.post(
        f"/api/assets/{token['id']}/rates",
        json={"rate": "2", "as_of": "2026-12-21T00:00:00Z", "note": ""},
    )
    assert empty_note_resp.status_code == 201
    assert empty_note_resp.json()["note"] is None


# ---------------------------------------------------------------------------
# GET /api/assets/{asset_id}/rates: ordering, filtering, limit, errors
# ---------------------------------------------------------------------------


def test_get_asset_rates_ordering_tiebreaking_filtering_limit_and_errors(
    client: httpx.Client,
) -> None:
    asset_a = _create_asset(client, name=_next_tag("ListAsset"))
    quote_usd = _create_asset(client, name=_next_tag("ListUSD"))
    quote_eur = _create_asset(client, name=_next_tag("ListEUR"))
    quote_jpy = _create_asset(client, name=_next_tag("ListJPY"))

    # Empty history initially.
    init_resp = client.get(f"/api/assets/{asset_a['id']}/rates")
    assert init_resp.status_code == 200
    assert init_resp.json() == []

    # Insert out of chronological order and with same-timestamp ties.
    r_day2_usd = _create_rate(
        client,
        asset_a["id"],
        "102",
        quote_asset_id=quote_usd["id"],
        as_of="2026-03-02T08:00:00Z",
    )
    r_day1_usd = _create_rate(
        client,
        asset_a["id"],
        "101",
        quote_asset_id=quote_usd["id"],
        as_of="2026-03-01T08:00:00Z",
    )
    r_day3_usd_1 = _create_rate(
        client,
        asset_a["id"],
        "103.1",
        quote_asset_id=quote_usd["id"],
        as_of="2026-03-03T08:00:00Z",
    )
    r_day3_usd_2 = _create_rate(
        client,
        asset_a["id"],
        "103.2",
        quote_asset_id=quote_usd["id"],
        as_of="2026-03-03T08:00:00Z",
    )
    r_day4_eur = _create_rate(
        client,
        asset_a["id"],
        "95",
        quote_asset_id=quote_eur["id"],
        as_of="2026-03-04T08:00:00Z",
    )
    r_day2_eur = _create_rate(
        client,
        asset_a["id"],
        "92",
        quote_asset_id=quote_eur["id"],
        as_of="2026-03-02T08:00:00Z",
    )
    assert r_day3_usd_2["id"] > r_day3_usd_1["id"]
    assert r_day2_eur["id"] > r_day2_usd["id"]

    # Unfiltered GET orders by (as_of DESC, id DESC) across all quote assets.
    all_resp = client.get(f"/api/assets/{asset_a['id']}/rates")
    assert all_resp.status_code == 200
    all_rates = all_resp.json()
    for row in all_rates:
        _assert_asset_rate_shape(row, expected_source="manual")
    assert [r["id"] for r in all_rates] == [
        r_day4_eur["id"],
        r_day3_usd_2["id"],
        r_day3_usd_1["id"],
        r_day2_eur["id"],
        r_day2_usd["id"],
        r_day1_usd["id"],
    ]

    # Filter by quote_asset_id.
    usd_resp = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"quote_asset_id": quote_usd["id"]},
    )
    assert usd_resp.status_code == 200
    assert [r["id"] for r in usd_resp.json()] == [
        r_day3_usd_2["id"],
        r_day3_usd_1["id"],
        r_day2_usd["id"],
        r_day1_usd["id"],
    ]

    eur_resp = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"quote_asset_id": quote_eur["id"]},
    )
    assert eur_resp.status_code == 200
    assert [r["id"] for r in eur_resp.json()] == [r_day4_eur["id"], r_day2_eur["id"]]

    jpy_resp = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"quote_asset_id": quote_jpy["id"]},
    )
    assert jpy_resp.status_code == 200
    assert jpy_resp.json() == []

    # Inclusive start/end with timezone offsets and microsecond truncation.
    range_resp = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={
            "quote_asset_id": quote_usd["id"],
            "start": "2026-03-02T00:00:00-08:00",
            "end": "2026-03-03T10:00:00.999999+02:00",
        },
    )
    assert range_resp.status_code == 200
    assert [r["id"] for r in range_resp.json()] == [
        r_day3_usd_2["id"],
        r_day3_usd_1["id"],
        r_day2_usd["id"],
    ]

    # Exact point match start == end returns both tied rows newest-first.
    point_resp = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"start": "2026-03-03T08:00:00Z", "end": "2026-03-03T08:00:00Z"},
    )
    assert point_resp.status_code == 200
    assert [r["id"] for r in point_resp.json()] == [
        r_day3_usd_2["id"],
        r_day3_usd_1["id"],
    ]

    # start-only and end-only bounds.
    start_only = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"start": "2026-03-03T08:00:00Z"},
    )
    assert start_only.status_code == 200
    assert [r["id"] for r in start_only.json()] == [
        r_day4_eur["id"],
        r_day3_usd_2["id"],
        r_day3_usd_1["id"],
    ]

    end_only = client.get(
        f"/api/assets/{asset_a['id']}/rates",
        params={"end": "2026-03-01T08:00:00Z"},
    )
    assert end_only.status_code == 200
    assert [r["id"] for r in end_only.json()] == [r_day1_usd["id"]]

    # limit bounds (1..500).
    lim1 = client.get(f"/api/assets/{asset_a['id']}/rates", params={"limit": 1})
    assert lim1.status_code == 200
    assert [r["id"] for r in lim1.json()] == [r_day4_eur["id"]]

    lim2 = client.get(f"/api/assets/{asset_a['id']}/rates", params={"limit": 2})
    assert lim2.status_code == 200
    assert [r["id"] for r in lim2.json()] == [r_day4_eur["id"], r_day3_usd_2["id"]]

    lim500 = client.get(f"/api/assets/{asset_a['id']}/rates", params={"limit": 500})
    assert lim500.status_code == 200
    assert len(lim500.json()) == 6

    # Invalid query params -> 422.
    invalid_queries: list[dict[str, Any]] = [
        {"limit": 0},
        {"limit": -1},
        {"limit": 501},
        {"start": "2026-03-02T08:00:00"},
        {"start": "2026-03-02"},
        {"start": "not-a-time"},
        {"end": "2026-03-02T08:00:00"},
        {"end": "2026-03-02"},
        {"start": "9999-12-31T23:59:59-08:00"},
        {"start": "0001-01-01T00:00:00+08:00"},
        {"end": "9999-12-31T23:59:59-08:00"},
        {"end": "0001-01-01T00:00:00+08:00"},
        {"start": "2026-03-04T08:00:00Z", "end": "2026-03-02T08:00:00Z"},
        # Cross-timezone start (13:00Z) > end (12:00Z)
        {"start": "2026-03-02T05:00:00-08:00", "end": "2026-03-02T12:00:00Z"},
    ]
    for params in invalid_queries:
        bad = client.get(f"/api/assets/{asset_a['id']}/rates", params=params)
        assert bad.status_code == 422, f"Expected 422 for query {params!r}"

    # Unknown and >int64 asset_id or quote_asset_id -> 404.
    for missing_id in (99999999, 999999999999999999999999):
        assert client.get(f"/api/assets/{missing_id}/rates").status_code == 404
        assert (
            client.get(
                f"/api/assets/{asset_a['id']}/rates",
                params={"quote_asset_id": missing_id},
            ).status_code
            == 404
        )


def test_get_asset_rates_defaults_to_newest_100(client: httpx.Client) -> None:
    asset = _create_asset(client, name=_next_tag("PageAsset"))
    quote = _create_asset(client, name=_next_tag("PageQuote"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    created_ids = [
        _create_rate(
            client,
            asset["id"],
            str(day + 1),
            quote_asset_id=quote["id"],
            as_of=(start + timedelta(days=day)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )["id"]
        for day in range(101)
    ]
    newest_first = created_ids[::-1]

    default_resp = client.get(f"/api/assets/{asset['id']}/rates")
    assert default_resp.status_code == 200
    assert [row["id"] for row in default_resp.json()] == newest_first[:100]

    max_resp = client.get(f"/api/assets/{asset['id']}/rates", params={"limit": 500})
    assert max_resp.status_code == 200
    assert [row["id"] for row in max_resp.json()] == newest_first


# ---------------------------------------------------------------------------
# DELETE /api/assets/{asset_id}/rates/{rate_id}
# ---------------------------------------------------------------------------


def test_delete_asset_rate_ledger_history_and_error_cases(client: httpx.Client) -> None:
    asset_a = _create_asset(client, name=_next_tag("DelAssetA"))
    asset_b = _create_asset(client, name=_next_tag("DelAssetB"))
    quote_usd = _create_asset(client, name=_next_tag("DelUSD"))

    r1 = _create_rate(
        client,
        asset_a["id"],
        "50",
        quote_asset_id=quote_usd["id"],
        as_of="2026-04-01T12:00:00Z",
    )
    r2 = _create_rate(
        client,
        asset_a["id"],
        "55",
        quote_asset_id=quote_usd["id"],
        as_of="2026-04-02T12:00:00Z",
    )
    rb = _create_rate(
        client,
        asset_b["id"],
        "75",
        quote_asset_id=quote_usd["id"],
        as_of="2026-04-02T12:00:00Z",
    )

    # Delete with custom trimmed reason.
    prev_head = _head_commit_id(client)
    del1 = client.delete(
        f"/api/assets/{asset_a['id']}/rates/{r1['id']}",
        params={"reason": "  Remove duplicate quote  "},
    )
    assert del1.status_code == 204
    assert del1.content == b""
    del1_commit = _assert_new_commit(
        client, prev_head, expected_reason="Remove duplicate quote"
    )
    assert _has_patch(
        del1_commit, tables=ASSET_RATE_TABLES, op="delete", row_pk=r1["id"]
    )
    assert [
        r["id"] for r in client.get(f"/api/assets/{asset_a['id']}/rates").json()
    ] == [r2["id"]]

    # Delete with omitted reason uses default "Delete asset rate".
    prev_head = _head_commit_id(client)
    del2 = client.delete(f"/api/assets/{asset_a['id']}/rates/{r2['id']}")
    assert del2.status_code == 204
    assert del2.content == b""
    del2_commit = _assert_new_commit(
        client, prev_head, expected_reason="Delete asset rate"
    )
    assert _has_patch(
        del2_commit, tables=ASSET_RATE_TABLES, op="delete", row_pk=r2["id"]
    )
    assert client.get(f"/api/assets/{asset_a['id']}/rates").json() == []

    # Invalid reason query params -> 422 without deleting rb or committing.
    prev_head = _head_commit_id(client)
    for bad_reason in ("", "   ", "R" * 201):
        bad_del = client.delete(
            f"/api/assets/{asset_b['id']}/rates/{rb['id']}",
            params={"reason": bad_reason},
        )
        assert bad_del.status_code == 422, (
            f"Expected 422 for DELETE reason={bad_reason!r}"
        )

    # Already deleted, mismatched asset_id/rate_id, unknown, and >int64 -> 404.
    assert (
        client.delete(f"/api/assets/{asset_a['id']}/rates/{r2['id']}").status_code
        == 404
    )
    assert (
        client.delete(f"/api/assets/{asset_a['id']}/rates/{rb['id']}").status_code
        == 404
    )
    for missing_id in (99999999, 999999999999999999999999):
        assert (
            client.delete(f"/api/assets/{missing_id}/rates/{rb['id']}").status_code
            == 404
        )
        assert (
            client.delete(f"/api/assets/{asset_b['id']}/rates/{missing_id}").status_code
            == 404
        )
    assert _head_commit_id(client) == prev_head

    # rb remains intact after all failed deletes.
    assert [
        r["id"] for r in client.get(f"/api/assets/{asset_b['id']}/rates").json()
    ] == [rb["id"]]


# ---------------------------------------------------------------------------
# GET /api/asset-rates/latest: tie-breaking, rollback, quote switching, errors
# ---------------------------------------------------------------------------


def test_latest_asset_rates_tiebreaking_rollback_quote_switching_and_errors(
    client: httpx.Client,
) -> None:
    prefix = _next_tag("Latest")
    usd = _create_asset(client, name=f"{prefix}-USD")
    eur = _create_asset(client, name=f"{prefix}-EUR")
    asset_x = _create_asset(client, name=f"{prefix}-AssetX")
    unrated_a = _create_asset(client, name=f"{prefix}-Alpha")
    unrated_b1 = _create_asset(client, name=f"{prefix}-Beta")
    unrated_b2 = _create_asset(client, name=f"{prefix}-Beta")
    assert unrated_b1["id"] < unrated_b2["id"]

    _set_base_asset(client, usd["id"])

    r1 = _create_rate(
        client,
        asset_x["id"],
        "100",
        quote_asset_id=usd["id"],
        as_of="2026-08-01T12:00:00Z",
    )
    r2 = _create_rate(
        client,
        asset_x["id"],
        "110",
        quote_asset_id=usd["id"],
        as_of="2026-08-10T12:00:00Z",
    )
    r3 = _create_rate(
        client,
        asset_x["id"],
        "0.00",
        quote_asset_id=usd["id"],
        as_of="2026-08-10T12:00:00Z",
    )
    r_eur = _create_rate(
        client,
        asset_x["id"],
        "91.250",
        quote_asset_id=eur["id"],
        as_of="2026-08-05T12:00:00Z",
    )
    assert r3["id"] > r2["id"]

    # Default latest matches GET /api/assets ordering (name ASC, id ASC) and breaks ties by id DESC.
    assets = client.get("/api/assets").json()
    latest_resp = client.get("/api/asset-rates/latest")
    assert latest_resp.status_code == 200
    latest = latest_resp.json()
    assert [e["asset_id"] for e in latest] == [a["id"] for a in assets]
    for entry in latest:
        _assert_effective_asset_rate_shape(entry)

    scoped_ids = {
        unrated_a["id"],
        asset_x["id"],
        unrated_b1["id"],
        unrated_b2["id"],
        eur["id"],
        usd["id"],
    }
    assert [e["asset_id"] for e in latest if e["asset_id"] in scoped_ids] == [
        unrated_a["id"],
        asset_x["id"],
        unrated_b1["id"],
        unrated_b2["id"],
        eur["id"],
        usd["id"],
    ]

    by_id = {e["asset_id"]: e for e in latest}
    assert by_id[usd["id"]] == {
        "asset_id": usd["id"],
        "quote_asset_id": usd["id"],
        "rate": "1",
        "as_of": None,
        "source": "identity",
        "is_identity": True,
    }
    # r3 ("0") wins same-timestamp tie-break over r2 ("110") and is NOT treated as null.
    assert by_id[asset_x["id"]] == {
        "asset_id": asset_x["id"],
        "quote_asset_id": usd["id"],
        "rate": "0",
        "as_of": "2026-08-10T12:00:00Z",
        "source": "manual",
        "is_identity": False,
    }
    for unrated in (unrated_a, unrated_b1, unrated_b2, eur):
        assert by_id[unrated["id"]] == {
            "asset_id": unrated["id"],
            "quote_asset_id": usd["id"],
            "rate": None,
            "as_of": None,
            "source": None,
            "is_identity": False,
        }

    # Explicit quote_asset_id different from base_asset_id.
    eur_latest_resp = client.get(
        "/api/asset-rates/latest", params={"quote_asset_id": eur["id"]}
    )
    assert eur_latest_resp.status_code == 200
    eur_by_id = {e["asset_id"]: e for e in eur_latest_resp.json()}
    assert eur_by_id[eur["id"]] == {
        "asset_id": eur["id"],
        "quote_asset_id": eur["id"],
        "rate": "1",
        "as_of": None,
        "source": "identity",
        "is_identity": True,
    }
    assert eur_by_id[asset_x["id"]] == {
        "asset_id": asset_x["id"],
        "quote_asset_id": eur["id"],
        "rate": "91.25",
        "as_of": "2026-08-05T12:00:00Z",
        "source": "manual",
        "is_identity": False,
    }
    assert eur_by_id[usd["id"]]["rate"] is None
    assert eur_by_id[usd["id"]]["is_identity"] is False

    # Changing base_asset_id immediately changes default GET /api/asset-rates/latest.
    _set_base_asset(client, eur["id"])
    switched_by_id = {
        e["asset_id"]: e for e in client.get("/api/asset-rates/latest").json()
    }
    assert switched_by_id[eur["id"]]["is_identity"] is True
    assert switched_by_id[asset_x["id"]]["rate"] == "91.25"
    _set_base_asset(client, usd["id"])

    # Point-in-time as_of with timezone offset & microsecond truncation.
    tz_cutoff_resp = client.get(
        "/api/asset-rates/latest",
        params={"as_of": "2026-08-01T04:00:00.999999-08:00"},
    )
    assert tz_cutoff_resp.status_code == 200
    tz_by_id = {e["asset_id"]: e for e in tz_cutoff_resp.json()}
    assert tz_by_id[asset_x["id"]]["rate"] == "100"
    assert tz_by_id[asset_x["id"]]["as_of"] == "2026-08-01T12:00:00Z"

    before_resp = client.get(
        "/api/asset-rates/latest",
        params={"as_of": "2026-08-01T11:59:59Z"},
    )
    assert before_resp.status_code == 200
    before_by_id = {e["asset_id"]: e for e in before_resp.json()}
    assert before_by_id[usd["id"]]["rate"] == "1"
    assert before_by_id[usd["id"]]["is_identity"] is True
    assert before_by_id[asset_x["id"]]["rate"] is None

    # Newly created asset with no rates appears with null rate fields.
    brand_new = _create_asset(client, name=f"{prefix}-ZetaNew")
    after_new_by_id = {
        e["asset_id"]: e for e in client.get("/api/asset-rates/latest").json()
    }
    assert after_new_by_id[brand_new["id"]] == {
        "asset_id": brand_new["id"],
        "quote_asset_id": usd["id"],
        "rate": None,
        "as_of": None,
        "source": None,
        "is_identity": False,
    }

    # Deleting latest rate rolls back immediately: r3 -> r2 -> r1 -> null.
    assert (
        client.delete(f"/api/assets/{asset_x['id']}/rates/{r3['id']}").status_code
        == 204
    )
    after_del_r3 = {
        e["asset_id"]: e for e in client.get("/api/asset-rates/latest").json()
    }[asset_x["id"]]
    assert after_del_r3["rate"] == "110"
    assert after_del_r3["as_of"] == "2026-08-10T12:00:00Z"

    assert (
        client.delete(f"/api/assets/{asset_x['id']}/rates/{r2['id']}").status_code
        == 204
    )
    after_del_r2 = {
        e["asset_id"]: e for e in client.get("/api/asset-rates/latest").json()
    }[asset_x["id"]]
    assert after_del_r2["rate"] == "100"
    assert after_del_r2["as_of"] == "2026-08-01T12:00:00Z"

    assert (
        client.delete(f"/api/assets/{asset_x['id']}/rates/{r1['id']}").status_code
        == 204
    )
    after_del_r1 = {
        e["asset_id"]: e for e in client.get("/api/asset-rates/latest").json()
    }[asset_x["id"]]
    assert after_del_r1 == {
        "asset_id": asset_x["id"],
        "quote_asset_id": usd["id"],
        "rate": None,
        "as_of": None,
        "source": None,
        "is_identity": False,
    }
    # EUR rate remains untouched.
    eur_still = {
        e["asset_id"]: e
        for e in client.get(
            "/api/asset-rates/latest", params={"quote_asset_id": eur["id"]}
        ).json()
    }[asset_x["id"]]
    assert eur_still["rate"] == r_eur["rate"]

    # Error cases: unknown/>int64 quote_asset_id -> 404; invalid/naive as_of -> 422.
    for missing_id in (99999999, 999999999999999999999999):
        assert (
            client.get(
                "/api/asset-rates/latest", params={"quote_asset_id": missing_id}
            ).status_code
            == 404
        )
    for bad_ts in (
        "2026-08-10T12:00:00",
        "2026-08-10",
        "",
        "   ",
        "not-a-timestamp",
        "2026-02-30T00:00:00Z",
        "9999-12-31T23:59:59-08:00",
        "0001-01-01T00:00:00+08:00",
    ):
        resp = client.get("/api/asset-rates/latest", params={"as_of": bad_ts})
        assert resp.status_code == 422, f"Expected 422 for latest as_of={bad_ts!r}"
