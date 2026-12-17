"""Comprehensive unit tests for manual assets, accounts, holdings, snapshots, and seeding."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from app import models
from app.config import Settings
from app.db import Base, build_engine, build_session_factory
from app.ledger import (
    LedgerCommit,
    LedgerPatch,
    install_ledger_triggers,
    ledger_commit,
    verify_ledger_triggers,
)
from app.main import create_app
from app.models import Account, AppSetting, Asset, AssetRate, Holding, HoldingSnapshot
from app.services.accounts import ensure_unknown_asset, get_or_create_unknown_asset
from app.services.seed import seed_database
from app.validation import (
    MAX_INT64,
    MIN_INT64,
    normalize_optional_currency,
    normalize_optional_symbol,
    normalize_reason,
    normalize_utc_timestamp,
    parse_positive_int64_str,
)
from fastapi import FastAPI
from sqlalchemy import event, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_ = models.__all__

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"

ASSET_OUT_KEYS = {
    "id",
    "name",
    "symbol",
    "is_unknown",
    "notes",
    "created_at",
    "updated_at",
}
ACCOUNT_OUT_KEYS = {
    "id",
    "name",
    "source",
    "institution_name",
    "mask",
    "status",
    "archived_at",
    "notes",
    "created_at",
    "updated_at",
    "holdings",
}
HOLDING_OUT_KEYS = {
    "id",
    "account_id",
    "asset",
    "source",
    "quantity",
    "as_of",
    "notes",
    "created_at",
    "updated_at",
}
RATE_OUT_KEYS = {
    "id",
    "asset_id",
    "quote_asset_id",
    "rate",
    "as_of",
    "source",
    "note",
    "created_at",
}
SNAPSHOT_OUT_KEYS = {
    "id",
    "holding_id",
    "quantity",
    "as_of",
    "source",
    "note",
    "created_at",
}


class SyncAsgiClient:
    """Zero-warning synchronous wrapper around httpx.AsyncClient + ASGITransport."""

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

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


@pytest.fixture()
def db_session(tmp_path: Path) -> Iterator[Session]:
    engine = build_engine(f"sqlite:///{tmp_path / 'accounts_unit.db'}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    factory = build_session_factory(engine)
    with factory() as session:
        yield session
    engine.dispose()


@pytest.fixture()
def api_client(tmp_path: Path) -> Iterator[SyncAsgiClient]:
    db_path = tmp_path / "api_unit.db"
    app = create_app(Settings(database_url=f"sqlite:///{db_path}"))
    with SyncAsgiClient(app) as client:
        yield client


# ---------------------------------------------------------------------------
# Validation helpers: timestamps, symbols, currencies, reasons
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-16T08:00:00Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T00:00:00-08:00", "2026-12-16T08:00:00Z"),
        ("2026-12-16T10:30:00+02:30", "2026-12-16T08:00:00Z"),
        ("2026-12-16T08:00:00.999999Z", "2026-12-16T08:00:00Z"),
        ("2026-12-16T23:59:59.999999Z", "2026-12-16T23:59:59Z"),
        ("  2026-12-16T00:00:00.750-08:00  ", "2026-12-16T08:00:00Z"),
        ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
        ("9999-12-31T23:59:59Z", "9999-12-31T23:59:59Z"),
    ],
)
def test_normalize_utc_timestamp_valid(raw: str, expected: str) -> None:
    assert normalize_utc_timestamp(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "2026-12-16",
        "2026-12-16T08:00:00",
        "2026-12-16 08:00:00",
        "2026-02-30T00:00:00Z",
        "9999-12-31T23:59:59-08:00",
        "0001-01-01T00:00:00+08:00",
        "not-a-timestamp",
        1734336000,
        None,
        True,
    ],
)
def test_normalize_utc_timestamp_rejects_invalid(bad: object) -> None:
    with pytest.raises(ValueError):
        normalize_utc_timestamp(bad)


def test_symbol_currency_and_reason_helpers() -> None:
    assert normalize_optional_symbol(None) is None
    assert normalize_optional_symbol("   ") is None
    assert normalize_optional_symbol("  brk.b  ") == "BRK.B"
    with pytest.raises(ValueError):
        normalize_optional_symbol("V T I")
    with pytest.raises(ValueError):
        normalize_optional_symbol("A" * 33)

    assert normalize_optional_currency(None) is None
    assert normalize_optional_currency(" usd ") == "USD"
    for bad_ccy in ("", "   ", "US", "USDT", "123", "U$D", 123):
        with pytest.raises(ValueError):
            normalize_optional_currency(bad_ccy)

    assert normalize_reason("  Update balance  ") == "Update balance"
    with pytest.raises(ValueError):
        normalize_reason("   ")
    with pytest.raises(ValueError):
        normalize_reason("x" * 201)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", 1),
        (" 001 ", 1),
        ("42", 42),
        (str(MAX_INT64), MAX_INT64),
        ("000" + str(MAX_INT64), MAX_INT64),
    ],
)
def test_parse_positive_int64_str_valid(raw: str, expected: int) -> None:
    assert parse_positive_int64_str(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "0",
        "000",
        "-1",
        "+1",
        "1.5",
        "1_0",
        "1e3",
        "USD",
        "1 2",
        "\u0661",
        1,
        None,
    ],
)
def test_parse_positive_int64_str_rejects_malformed(bad: object) -> None:
    with pytest.raises(ValueError):
        parse_positive_int64_str(bad)


@pytest.mark.parametrize(
    "huge",
    [str(MAX_INT64 + 1), "9" * 20, "0" * 10 + "9" * 30, "9" * 5000],
)
def test_parse_positive_int64_str_flags_out_of_range(huge: str) -> None:
    with pytest.raises(OverflowError):
        parse_positive_int64_str(huge)


# ---------------------------------------------------------------------------
# Model constraints and strict ledger triggers across asset/account/holding tables
# ---------------------------------------------------------------------------


def test_model_constraints_and_ledger_triggers(db_session: Session) -> None:
    now = "2026-12-16T08:00:00Z"

    # Untracked direct INSERT is aborted for every domain table.
    db_session.add(Asset(name="Cash", symbol="USD", created_at=now, updated_at=now))
    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.commit()
    db_session.rollback()

    db_session.add(Account(name="Checking", created_at=now, updated_at=now))
    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.commit()
    db_session.rollback()

    # Create valid rows inside ledger_commit.
    with ledger_commit(db_session, actor="test", reason="Seed rows"):
        a1 = Asset(name="Property A", symbol=None, created_at=now, updated_at=now)
        a2 = Asset(name="Property B", symbol=None, created_at=now, updated_at=now)
        a3 = Asset(name="US Dollar", symbol="USD", created_at=now, updated_at=now)
        acct = Account(name="Main", created_at=now, updated_at=now)
        db_session.add_all([a1, a2, a3, acct])
        db_session.flush()
        holding = Holding(
            account_id=acct.id,
            asset_id=a3.id,
            quantity="100",
            as_of=now,
            created_at=now,
            updated_at=now,
        )
        db_session.add(holding)
        db_session.flush()
        snap = HoldingSnapshot(
            holding_id=holding.id,
            quantity="100",
            as_of=now,
            created_at=now,
        )
        db_session.add(snap)
        db_session.add(
            AssetRate(
                asset_id=a1.id,
                quote_asset_id=a3.id,
                rate="640000",
                as_of=now,
                created_at=now,
            )
        )

    # Multiple NULL symbols succeed, duplicate non-null symbol fails.
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Duplicate symbol"),
    ):
        db_session.add(
            Asset(name="Dollar 2", symbol="USD", created_at=now, updated_at=now)
        )

    # Invalid account status rejected by CheckConstraint.
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Bad status"),
    ):
        db_session.add(
            Account(name="Bad", status="deleted", created_at=now, updated_at=now)
        )

    # Duplicate (account_id, asset_id) rejected by UniqueConstraint.
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Duplicate holding"),
    ):
        db_session.add(
            Holding(
                account_id=acct.id,
                asset_id=a3.id,
                quantity="50",
                created_at=now,
                updated_at=now,
            )
        )

    # Self-quoted asset rate rejected by CheckConstraint.
    with (
        pytest.raises(IntegrityError, match="ck_asset_rate_distinct_assets"),
        ledger_commit(db_session, actor="test", reason="Self rate"),
    ):
        db_session.add(
            AssetRate(
                asset_id=a3.id,
                quote_asset_id=a3.id,
                rate="1",
                as_of=now,
                created_at=now,
            )
        )

    # Untracked UPDATE / DELETE on holding, holding_snapshot, asset_rate are aborted.
    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.execute(text("UPDATE holding SET quantity = '999'"))
    db_session.rollback()

    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.execute(text("DELETE FROM holding_snapshot"))
    db_session.rollback()

    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.execute(text("UPDATE asset_rate SET rate = '1'"))
    db_session.rollback()

    # Check ledger_patch recorded inserts for all 5 tables in the first commit.
    tables_patched = set(db_session.scalars(select(LedgerPatch.table_name)).all())
    assert tables_patched == {
        "asset",
        "account",
        "holding",
        "holding_snapshot",
        "asset_rate",
    }


# ---------------------------------------------------------------------------
# Alembic migration: legacy 0001 -> 0002, downgrade -> 0001, re-upgrade -> 0002
# ---------------------------------------------------------------------------


def test_alembic_upgrade_from_legacy_0001_and_downgrade_roundtrip(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_0001.db"
    db_url = f"sqlite:///{db_path}"
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url

    # Build a DB that genuinely looks like revision 0001 BEFORE the 4 new tables existed.
    engine = build_engine(db_url)
    try:
        legacy_meta = Base.metadata.__class__()
        for tname in (
            "ledger_commit",
            "ledger_patch",
            "_ledger_active_commit",
            "app_setting",
        ):
            Base.metadata.tables[tname].to_metadata(legacy_meta)
        with engine.begin() as conn:
            legacy_meta.create_all(conn)
            install_ledger_triggers(conn, legacy_meta)
            conn.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0001_initial_schema')")
            )
    finally:
        engine.dispose()

    # Upgrade legacy 0001 -> head (0002).
    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )

    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            table_names = set(inspect(conn).get_table_names())
            assert {"asset", "account", "holding", "holding_snapshot"}.issubset(
                table_names
            )
            holding_indexes = {
                idx["name"] for idx in inspect(conn).get_indexes("holding")
            }
            assert {"ix_holding_account_id", "ix_holding_asset_id"}.issubset(
                holding_indexes
            )
            snap_indexes = {
                idx["name"] for idx in inspect(conn).get_indexes("holding_snapshot")
            }
            assert {
                "ix_holding_snapshot_as_of",
                "ix_holding_snapshot_holding_as_of_id",
            }.issubset(snap_indexes)
            assert "ix_holding_snapshot_holding_id" not in snap_indexes
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()

    # Downgrade head -> 0001_initial_schema cleanly drops the 4 tables and keeps valid triggers.
    subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(BACKEND_DIR),
            "alembic",
            "downgrade",
            "0001_initial_schema",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            table_names = set(inspect(conn).get_table_names())
            assert {"asset", "account", "holding", "holding_snapshot"}.isdisjoint(
                table_names
            )
            assert "app_setting" in table_names
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()

    # Re-upgrade back to head works cleanly.
    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            table_names = set(inspect(conn).get_table_names())
            assert {"asset", "account", "holding", "holding_snapshot"}.issubset(
                table_names
            )
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()


def test_alembic_0002_upgrade_ignores_future_uncreated_tables_in_metadata(
    tmp_path: Path,
) -> None:
    """Running 0002.upgrade() must succeed even if a future migration adds tables to Base."""
    db_path = tmp_path / "forward_compat_0001.db"
    db_url = f"sqlite:///{db_path}"
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url

    engine = build_engine(db_url)
    try:
        legacy_meta = Base.metadata.__class__()
        for tname in (
            "ledger_commit",
            "ledger_patch",
            "_ledger_active_commit",
            "app_setting",
        ):
            Base.metadata.tables[tname].to_metadata(legacy_meta)
        with engine.begin() as conn:
            legacy_meta.create_all(conn)
            install_ledger_triggers(conn, legacy_meta)
            conn.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0001_initial_schema')")
            )
    finally:
        engine.dispose()

    script = (
        "from alembic import command\n"
        "from alembic.config import Config\n"
        "from sqlalchemy import Column, Integer, Table\n"
        "from app.db import Base\n"
        "Table('future_0003_table', Base.metadata, Column('id', Integer, primary_key=True))\n"
        "cfg = Config('alembic.ini')\n"
        "command.upgrade(cfg, '0002_accounts_and_holdings')\n"
    )
    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "python", "-c", script],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )

    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            table_names = set(inspect(conn).get_table_names())
            assert {"asset", "account", "holding", "holding_snapshot"}.issubset(
                table_names
            )
            assert "future_0003_table" not in table_names
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# API / Service behavior via TestClient
# ---------------------------------------------------------------------------


def test_assets_crud_validation_and_conflicts(api_client: SyncAsgiClient) -> None:
    # Create assets (trimmed, uppercased symbol, null symbol, blank -> null).
    r1 = api_client.post(
        "/api/assets",
        json={
            "name": "  US Dollar  ",
            "symbol": " usd ",
            "notes": "  Cash  ",
            "reason": "Add USD",
        },
    )
    assert r1.status_code == 201
    usd = r1.json()
    assert usd["name"] == "US Dollar"
    assert usd["symbol"] == "USD"
    assert usd["notes"] == "Cash"
    assert usd["created_at"].endswith("Z")

    # Multiple null-symbol assets are allowed (blank string normalizes to null).
    r2 = api_client.post("/api/assets", json={"name": "123 Main St", "symbol": "   "})
    assert r2.status_code == 201
    assert r2.json()["symbol"] is None

    r3 = api_client.post("/api/assets", json={"name": "456 Oak Ave"})
    assert r3.status_code == 201
    assert r3.json()["symbol"] is None

    # Duplicate non-null symbol (case-insensitive) -> 409 and no commit created.
    before_commits = api_client.get("/api/health").json()["commit_count"]
    dup = api_client.post("/api/assets", json={"name": "Another USD", "symbol": "usd"})
    assert dup.status_code == 409
    assert api_client.get("/api/health").json()["commit_count"] == before_commits

    # Invalid inputs -> 422.
    assert api_client.post("/api/assets", json={"name": "   "}).status_code == 422
    assert (
        api_client.post(
            "/api/assets", json={"name": "X", "symbol": "V T I"}
        ).status_code
        == 422
    )
    assert (
        api_client.post("/api/assets", json={"name": "X", "extra_field": 1}).status_code
        == 422
    )
    assert (
        api_client.post("/api/assets", json={"name": "X", "reason": "  "}).status_code
        == 422
    )
    assert (
        api_client.post("/api/assets", json={"name": "X", "reason": None}).status_code
        == 422
    )

    # List ordered by name ASC, id ASC.
    listed = api_client.get("/api/assets").json()
    assert [a["name"] for a in listed] == ["123 Main St", "456 Oak Ave", "US Dollar"]

    # Get single + 404.
    assert api_client.get(f"/api/assets/{usd['id']}").status_code == 200
    assert api_client.get("/api/assets/99999").status_code == 404

    # PATCH: updating with own symbol succeeds; clearing nullable fields works; null name -> 422.
    same_sym = api_client.patch(
        f"/api/assets/{usd['id']}",
        json={"symbol": "usd", "notes": "   ", "reason": "Clear notes"},
    )
    assert same_sym.status_code == 200
    assert same_sym.json()["symbol"] == "USD"
    assert same_sym.json()["notes"] is None

    assert (
        api_client.patch(f"/api/assets/{usd['id']}", json={"name": None}).status_code
        == 422
    )
    assert (
        api_client.patch(f"/api/assets/{usd['id']}", json={"name": "  "}).status_code
        == 422
    )
    assert (
        api_client.patch("/api/assets/99999", json={"name": "Nope"}).status_code == 404
    )

    # Conflicting symbol on another asset -> 409.
    other_id = r2.json()["id"]
    assert (
        api_client.patch(f"/api/assets/{other_id}", json={"symbol": "USD"}).status_code
        == 409
    )

    # Clear symbol explicitly with null.
    cleared = api_client.patch(f"/api/assets/{usd['id']}", json={"symbol": None})
    assert cleared.status_code == 200
    assert cleared.json()["symbol"] is None


def _extra_forbidden_fields(resp: httpx.Response) -> list[str]:
    """Body fields a 422 response rejected as unknown (Pydantic extra="forbid")."""
    return [
        str(err["loc"][-1])
        for err in resp.json()["detail"]
        if err["type"] == "extra_forbidden"
    ]


def test_accounts_atomic_create_archive_and_no_delete(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    vti = api_client.post(
        "/api/assets", json={"name": "Vanguard Total Stock Market ETF", "symbol": "VTI"}
    ).json()

    # Duplicate asset_id in initial_holdings -> 422, atomic (0 accounts, 0 new commits).
    commits_before = api_client.get("/api/health").json()["commit_count"]
    dup_resp = api_client.post(
        "/api/accounts",
        json={
            "name": "Bad Acct",
            "initial_holdings": [
                {"asset_id": usd["id"], "quantity": "10"},
                {"asset_id": usd["id"], "quantity": "20"},
            ],
        },
    )
    assert dup_resp.status_code == 422
    assert api_client.get("/api/accounts").json() == []
    assert api_client.get("/api/health").json()["commit_count"] == commits_before

    # Unknown asset_id in initial_holdings -> 404, atomic (0 accounts, 0 new commits).
    missing_resp = api_client.post(
        "/api/accounts",
        json={
            "name": "Bad Acct",
            "initial_holdings": [
                {"asset_id": usd["id"], "quantity": "10"},
                {"asset_id": 99999, "quantity": "5"},
            ],
        },
    )
    assert missing_resp.status_code == 404
    assert api_client.get("/api/accounts").json() == []
    assert api_client.get("/api/health").json()["commit_count"] == commits_before

    # Legacy valuation fields on initial holdings are rejected (extra="forbid").
    for legacy in ({"market_value_cents": 0}, {"valuation_currency": "USD"}):
        legacy_resp = api_client.post(
            "/api/accounts",
            json={
                "name": "Legacy Acct",
                "initial_holdings": [
                    {"asset_id": usd["id"], "quantity": "10", **legacy}
                ],
            },
        )
        assert legacy_resp.status_code == 422
    assert api_client.get("/api/accounts").json() == []

    # include_in_net_worth is not an account field: any value is rejected and nothing is written.
    for flag in (True, False, None):
        flag_resp = api_client.post(
            "/api/accounts", json={"name": "Flagged", "include_in_net_worth": flag}
        )
        assert flag_resp.status_code == 422
        assert _extra_forbidden_fields(flag_resp) == ["include_in_net_worth"]
    assert api_client.get("/api/accounts?include_archived=true").json() == []
    assert api_client.get("/api/health").json()["commit_count"] == commits_before

    # Atomic multi-holding create in ONE ledger commit.
    created = api_client.post(
        "/api/accounts",
        json={
            "name": "Brokerage",
            "institution_name": "  Vanguard  ",
            "mask": " 1234 ",
            "notes": "  Long-term  ",
            "reason": "Open brokerage account",
            "initial_holdings": [
                {
                    "asset_id": vti["id"],
                    "quantity": "10.500",
                    "as_of": "2026-12-16T00:00:00.999-08:00",
                    "notes": "ETF shares",
                    "note": "Initial purchase",
                },
                {
                    "asset_id": usd["id"],
                    "quantity": "250.00",
                },
            ],
        },
    )
    assert created.status_code == 201
    acct = created.json()
    assert set(acct) == ACCOUNT_OUT_KEYS
    assert acct["status"] == "active"
    assert acct["archived_at"] is None
    assert acct["source"] == "manual"
    assert acct["institution_name"] == "Vanguard"
    assert acct["mask"] == "1234"
    # Holdings ordered by asset.name ASC, holding.id ASC -> US Dollar before Vanguard...
    assert [h["asset"]["name"] for h in acct["holdings"]] == [
        "US Dollar",
        "Vanguard Total Stock Market ETF",
    ]
    assert acct["holdings"][0]["quantity"] == "250"
    assert acct["holdings"][1]["quantity"] == "10.5"
    assert acct["holdings"][1]["as_of"] == "2026-12-16T08:00:00Z"
    assert set(acct["holdings"][0]) == HOLDING_OUT_KEYS

    # Verify ONE ledger commit captured account + 2 holdings + 2 snapshots.
    assert api_client.get("/api/health").json()["commit_count"] == commits_before + 1
    head_commit = api_client.get("/api/history/commits?limit=1").json()[0]
    assert head_commit["actor"] == "user"
    assert head_commit["reason"] == "Open brokerage account"
    assert sorted(p["table_name"] for p in head_commit["patches"]) == [
        "account",
        "holding",
        "holding",
        "holding_snapshot",
        "holding_snapshot",
    ]

    # No DELETE /api/accounts/{id} endpoint.
    assert api_client.delete(f"/api/accounts/{acct['id']}").status_code == 405

    # Archive transition sets archived_at, re-archiving preserves archived_at, unarchiving clears.
    archived = api_client.patch(
        f"/api/accounts/{acct['id']}",
        json={
            "status": "archived",
            "institution_name": None,
            "reason": "Archive account",
        },
    )
    assert archived.status_code == 200
    archived_body = archived.json()
    assert archived_body["status"] == "archived"
    assert archived_body["archived_at"] is not None
    assert archived_body["institution_name"] is None
    first_archived_at = archived_body["archived_at"]

    # Active-only default omits archived; include_archived=true returns it; GET by id returns it.
    assert api_client.get("/api/accounts").json() == []
    assert len(api_client.get("/api/accounts?include_archived=true").json()) == 1
    assert api_client.get(f"/api/accounts/{acct['id']}").status_code == 200

    # Idempotent archive preserves archived_at.
    re_archived = api_client.patch(
        f"/api/accounts/{acct['id']}", json={"status": "archived"}
    )
    assert re_archived.status_code == 200
    assert re_archived.json()["archived_at"] == first_archived_at

    # Unarchive clears archived_at.
    unarchived = api_client.patch(
        f"/api/accounts/{acct['id']}", json={"status": "active"}
    )
    assert unarchived.status_code == 200
    assert unarchived.json()["status"] == "active"
    assert unarchived.json()["archived_at"] is None

    # Explicit nulls on non-nullable fields -> 422.
    for bad_patch in ({"name": None}, {"status": None}):
        assert (
            api_client.patch(f"/api/accounts/{acct['id']}", json=bad_patch).status_code
            == 422
        )

    # PATCH with include_in_net_worth is rejected, even alongside valid fields, and changes nothing.
    before_patch = api_client.get(f"/api/accounts/{acct['id']}").json()
    commits_before_patch = api_client.get("/api/health").json()["commit_count"]
    for flag_patch in (
        {"include_in_net_worth": False},
        {"include_in_net_worth": True},
        {"include_in_net_worth": None},
        {"name": "Renamed", "include_in_net_worth": False},
    ):
        flag_resp = api_client.patch(f"/api/accounts/{acct['id']}", json=flag_patch)
        assert flag_resp.status_code == 422
        assert _extra_forbidden_fields(flag_resp) == ["include_in_net_worth"]
    assert api_client.get(f"/api/accounts/{acct['id']}").json() == before_patch
    assert api_client.get("/api/health").json()["commit_count"] == commits_before_patch


def test_holdings_and_snapshots_lifecycle_recomputation_and_guards(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    vti = api_client.post("/api/assets", json={"name": "VTI", "symbol": "VTI"}).json()
    acct1 = api_client.post("/api/accounts", json={"name": "Checking"}).json()
    acct2 = api_client.post("/api/accounts", json={"name": "Other"}).json()

    # Add holding with invalid quantity or legacy valuation fields -> 422.
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings",
            json={"asset_id": usd["id"], "quantity": 100},
        ).status_code
        == 422
    )
    for legacy in (
        {"valuation_currency": "USD"},
        {"market_value_cents": 10050},
        {"market_value_cents": None},
    ):
        assert (
            api_client.post(
                f"/api/accounts/{acct1['id']}/holdings",
                json={"asset_id": usd["id"], "quantity": "100", **legacy},
            ).status_code
            == 422
        )

    # Add holding atomically (holding + initial snapshot in 1 commit).
    commits_before = api_client.get("/api/health").json()["commit_count"]
    h_resp = api_client.post(
        f"/api/accounts/{acct1['id']}/holdings",
        json={
            "asset_id": usd["id"],
            "quantity": "100.50",
            "as_of": "2026-12-10T12:00:00Z",
            "notes": "Primary cash",
            "note": "Initial snapshot",
            "reason": "Add USD holding",
        },
    )
    assert h_resp.status_code == 201
    holding = h_resp.json()
    assert holding["quantity"] == "100.5"
    assert set(holding) == HOLDING_OUT_KEYS
    assert api_client.get("/api/health").json()["commit_count"] == commits_before + 1

    # Duplicate holding -> 409; unknown asset -> 404; unknown account -> 404.
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings",
            json={"asset_id": usd["id"], "quantity": "1"},
        ).status_code
        == 409
    )
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings",
            json={"asset_id": 99999, "quantity": "1"},
        ).status_code
        == 404
    )
    assert (
        api_client.post(
            "/api/accounts/99999/holdings",
            json={"asset_id": vti["id"], "quantity": "1"},
        ).status_code
        == 404
    )

    # PATCH holding: update notes, omitted notes unchanged, clear notes, reject extra/mismatch.
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"notes": "Updated note"},
        ).json()["notes"]
        == "Updated note"
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"reason": "No-op touch"},
        ).json()["notes"]
        == "Updated note"
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"notes": None},
        ).json()["notes"]
        is None
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"notes": "x" * 2001},
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"quantity": "500"},
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct2['id']}/holdings/{holding['id']}",
            json={"notes": "Wrong account"},
        ).status_code
        == 404
    )

    base_snaps = api_client.get(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
    ).json()
    assert len(base_snaps) == 1
    assert set(base_snaps[0]) == SNAPSHOT_OUT_KEYS
    s1_id = base_snaps[0]["id"]

    # Legacy valuation fields on snapshots are rejected (extra="forbid").
    for legacy in ({"market_value_cents": 5000}, {"valuation_currency": "USD"}):
        assert (
            api_client.post(
                f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
                json={"quantity": "50", **legacy},
            ).status_code
            == 422
        )

    # Insert backdated snapshot -> holding cached values stay at 2026-12-10
    # and NO spurious holding update patch is emitted.
    s_back = api_client.post(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
        json={
            "quantity": "50",
            "as_of": "2026-12-01T12:00:00Z",
            "note": "Backdated",
            "reason": "Backdated snapshot",
        },
    )
    assert s_back.status_code == 201
    s_back_id = s_back.json()["id"]
    acct_after_back = api_client.get(f"/api/accounts/{acct1['id']}").json()
    assert acct_after_back["holdings"][0]["quantity"] == "100.5"
    assert acct_after_back["holdings"][0]["as_of"] == "2026-12-10T12:00:00Z"
    back_commit = api_client.get("/api/history/commits?limit=1").json()[0]
    assert back_commit["reason"] == "Backdated snapshot"
    assert [p["table_name"] for p in back_commit["patches"]] == ["holding_snapshot"]

    # Insert same-as_of snapshot -> tie-break by id DESC updates holding cache!
    s_tie = api_client.post(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
        json={
            "quantity": "125.25",
            "as_of": "2026-12-10T04:00:00-08:00",  # normalizes to 2026-12-10T12:00:00Z
            "note": "Same timestamp higher id",
        },
    )
    assert s_tie.status_code == 201
    s_tie_id = s_tie.json()["id"]
    assert s_tie.json()["as_of"] == "2026-12-10T12:00:00Z"
    acct_after_tie = api_client.get(f"/api/accounts/{acct1['id']}").json()
    assert acct_after_tie["holdings"][0]["quantity"] == "125.25"
    assert acct_after_tie["holdings"][0]["as_of"] == "2026-12-10T12:00:00Z"

    # List snapshots: ordering (as_of DESC, id DESC), range filtering, limit, error cases.
    all_snaps = api_client.get(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
    ).json()
    assert [s["id"] for s in all_snaps] == [s_tie_id, s1_id, s_back_id]

    filtered = api_client.get(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
        params={"start": "2026-12-01T12:00:00Z", "end": "2026-12-01T12:00:00Z"},
    ).json()
    assert [s["id"] for s in filtered] == [s_back_id]

    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            params={"start": ""},
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            params={"end": "   "},
        ).status_code
        == 422
    )

    limited = api_client.get(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
        params={"limit": 1},
    ).json()
    assert [s["id"] for s in limited] == [s_tie_id]

    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            params={"start": "2026-12-15T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            params={"start": "2026-12-01"},
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            params={"limit": 501},
        ).status_code
        == 422
    )

    # Archive account -> GET snapshots still works (200), mutations return 409!
    api_client.patch(f"/api/accounts/{acct1['id']}", json={"status": "archived"})
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
        ).status_code
        == 200
    )
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings",
            json={"asset_id": vti["id"], "quantity": "1"},
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}",
            json={"notes": "Nope"},
        ).status_code
        == 409
    )
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
            json={"quantity": "200"},
        ).status_code
        == 409
    )
    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s_tie_id}"
        ).status_code
        == 409
    )

    # Unarchive and test DELETE snapshot recomputation + reason validation + 404 mismatch.
    api_client.patch(f"/api/accounts/{acct1['id']}", json={"status": "active"})

    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s_tie_id}",
            params={"reason": "   "},
        ).status_code
        == 422
    )
    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s_tie_id}",
            params={"reason": "x" * 201},
        ).status_code
        == 422
    )
    assert (
        api_client.delete(
            f"/api/accounts/{acct2['id']}/holdings/{holding['id']}/snapshots/{s_tie_id}"
        ).status_code
        == 404
    )
    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/99999"
        ).status_code
        == 404
    )

    # Delete latest (s_tie_id) -> holding rolls back to s1 (100.5).
    del1 = api_client.delete(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s_tie_id}",
        params={"reason": "Remove erroneous snapshot"},
    )
    assert del1.status_code == 204
    assert del1.content == b""
    assert api_client.get(f"/api/accounts/{acct1['id']}").json()["holdings"][0][
        "quantity"
    ] == ("100.5")
    latest_commit = api_client.get("/api/history/commits?limit=1").json()[0]
    assert latest_commit["reason"] == "Remove erroneous snapshot"

    # Delete remaining two snapshots -> holding resets to quantity="0", as_of=None.
    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s1_id}"
        ).status_code
        == 204
    )
    assert (
        api_client.get(f"/api/accounts/{acct1['id']}").json()["holdings"][0]["quantity"]
        == "50"
    )

    assert (
        api_client.delete(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots/{s_back_id}"
        ).status_code
        == 204
    )
    reset_holding = api_client.get(f"/api/accounts/{acct1['id']}").json()["holdings"][0]
    assert reset_holding["quantity"] == "0"
    assert reset_holding["as_of"] is None


def test_noop_patches_emit_zero_commits_and_historical_delete_avoids_holding_patch(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets",
        json={"name": "US Dollar", "symbol": "USD", "notes": "Cash"},
    ).json()
    acct = api_client.post(
        "/api/accounts",
        json={
            "name": "Checking",
            "institution_name": "Mercury",
            "mask": "4821",
            "initial_holdings": [
                {
                    "asset_id": usd["id"],
                    "quantity": "100",
                    "as_of": "2026-12-10T12:00:00Z",
                    "notes": "Main cash",
                }
            ],
        },
    ).json()
    holding_id = acct["holdings"][0]["id"]

    # Add a historical (backdated) snapshot so we can later delete it as non-latest.
    old_snap = api_client.post(
        f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots",
        json={
            "quantity": "50",
            "as_of": "2026-12-01T12:00:00Z",
        },
    ).json()

    commits_before = api_client.get("/api/health").json()["commit_count"]

    # No-op PATCH on asset (empty and unchanged values) creates 0 commits.
    assert api_client.patch(f"/api/assets/{usd['id']}", json={}).status_code == 200
    assert (
        api_client.patch(
            f"/api/assets/{usd['id']}",
            json={"name": "US Dollar", "symbol": "usd", "notes": "Cash"},
        ).status_code
        == 200
    )

    # No-op PATCH on account (empty and unchanged values) creates 0 commits.
    assert api_client.patch(f"/api/accounts/{acct['id']}", json={}).status_code == 200
    assert (
        api_client.patch(
            f"/api/accounts/{acct['id']}",
            json={
                "name": "Checking",
                "institution_name": "Mercury",
                "mask": "4821",
                "status": "active",
            },
        ).status_code
        == 200
    )

    # No-op PATCH on holding (empty and unchanged notes) creates 0 commits.
    assert (
        api_client.patch(
            f"/api/accounts/{acct['id']}/holdings/{holding_id}", json={}
        ).status_code
        == 200
    )
    assert (
        api_client.patch(
            f"/api/accounts/{acct['id']}/holdings/{holding_id}",
            json={"notes": "Main cash"},
        ).status_code
        == 200
    )

    assert api_client.get("/api/health").json()["commit_count"] == commits_before

    # Deleting a non-latest historical snapshot emits only holding_snapshot delete (no holding update).
    del_old = api_client.delete(
        f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots/{old_snap['id']}",
        params={"reason": "Drop historical snapshot"},
    )
    assert del_old.status_code == 204
    del_commit = api_client.get("/api/history/commits?limit=1").json()[0]
    assert del_commit["reason"] == "Drop historical snapshot"
    assert [(p["table_name"], p["op"]) for p in del_commit["patches"]] == [
        ("holding_snapshot", "delete")
    ]

    # Archive account once (+1 commit), then idempotent re-archive creates 0 commits.
    archived = api_client.patch(
        f"/api/accounts/{acct['id']}", json={"status": "archived"}
    ).json()
    commits_after_archive = api_client.get("/api/health").json()["commit_count"]
    re_archived = api_client.patch(
        f"/api/accounts/{acct['id']}", json={"status": "archived"}
    ).json()
    assert re_archived["archived_at"] == archived["archived_at"]
    assert api_client.get("/api/health").json()["commit_count"] == commits_after_archive

    # No-op PATCH on holding of archived account still returns 409.
    assert (
        api_client.patch(
            f"/api/accounts/{acct['id']}/holdings/{holding_id}", json={}
        ).status_code
        == 409
    )


def test_extreme_timestamps_return_422_and_huge_ids_return_404(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    acct = api_client.post(
        "/api/accounts",
        json={
            "name": "Checking",
            "initial_holdings": [{"asset_id": usd["id"], "quantity": "10"}],
        },
    ).json()
    holding_id = acct["holdings"][0]["id"]

    # Extreme timestamps overflowing UTC bounds return 422 (never 500).
    for bad_ts in ("9999-12-31T23:59:59-08:00", "0001-01-01T00:00:00+08:00"):
        assert (
            api_client.post(
                f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots",
                json={"quantity": "15", "as_of": bad_ts},
            ).status_code
            == 422
        )
        assert (
            api_client.get(
                f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots",
                params={"start": bad_ts},
            ).status_code
            == 422
        )
        assert (
            api_client.get(
                f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots",
                params={"end": bad_ts},
            ).status_code
            == 422
        )

    # Integer IDs outside signed 64-bit SQLite bounds cleanly return 404 (never 500).
    for huge_id in (MAX_INT64 + 1, MIN_INT64 - 1, 10**30):
        assert api_client.get(f"/api/assets/{huge_id}").status_code == 404
        assert (
            api_client.patch(f"/api/assets/{huge_id}", json={"name": "X"}).status_code
            == 404
        )
        assert api_client.get(f"/api/accounts/{huge_id}").status_code == 404
        assert (
            api_client.patch(f"/api/accounts/{huge_id}", json={"name": "X"}).status_code
            == 404
        )
        assert (
            api_client.post(
                "/api/accounts",
                json={
                    "name": "Huge Ref",
                    "initial_holdings": [{"asset_id": huge_id, "quantity": "1"}],
                },
            ).status_code
            == 404
        )
        assert (
            api_client.post(
                f"/api/accounts/{huge_id}/holdings",
                json={"asset_id": usd["id"], "quantity": "1"},
            ).status_code
            == 404
        )
        assert (
            api_client.post(
                f"/api/accounts/{acct['id']}/holdings",
                json={"asset_id": huge_id, "quantity": "1"},
            ).status_code
            == 404
        )
        assert (
            api_client.patch(
                f"/api/accounts/{acct['id']}/holdings/{huge_id}",
                json={"notes": "Nope"},
            ).status_code
            == 404
        )
        assert (
            api_client.get(
                f"/api/accounts/{acct['id']}/holdings/{huge_id}/snapshots"
            ).status_code
            == 404
        )
        assert (
            api_client.post(
                f"/api/accounts/{acct['id']}/holdings/{huge_id}/snapshots",
                json={"quantity": "1"},
            ).status_code
            == 404
        )
        assert (
            api_client.delete(
                f"/api/accounts/{acct['id']}/holdings/{holding_id}/snapshots/{huge_id}"
            ).status_code
            == 404
        )


def test_unrelated_integrity_error_is_not_masked_as_conflict(
    db_session: Session,
) -> None:
    from app.schemas import AssetCreateIn
    from app.services.accounts import _is_unique_violation, create_asset

    unrelated = IntegrityError(
        "INSERT", {}, Exception("CHECK constraint failed: ck_something")
    )
    assert not _is_unique_violation(unrelated, "UNIQUE constraint failed: asset.symbol")
    matching = IntegrityError(
        "INSERT", {}, Exception("UNIQUE constraint failed: asset.symbol")
    )
    assert _is_unique_violation(matching, "UNIQUE constraint failed: asset.symbol")

    # Dropping the active-commit sentinel trigger or firing a CHECK error must re-raise IntegrityError.
    db_session.execute(
        text(
            "CREATE TRIGGER trg_test_fail_asset BEFORE INSERT ON asset "
            "BEGIN SELECT RAISE(ABORT, 'CHECK constraint failed: custom_guard'); END;"
        )
    )
    db_session.commit()
    with pytest.raises(IntegrityError, match="custom_guard"):
        create_asset(db_session, AssetCreateIn(name="Blocked", symbol="BLK"))


# ---------------------------------------------------------------------------
# Seeding: realistic (single commit, idempotent, consistent caches) & empty
# ---------------------------------------------------------------------------


def test_seed_realistic_is_single_commit_idempotent_and_consistent(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'seed_realistic.db'}"
    settings = Settings(database_url=db_url)
    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        factory = build_session_factory(engine)
        with factory() as session:
            counts = seed_database(session, settings, profile="realistic")
            assert counts["settings"] == 2
            assert counts["assets"] >= 3
            assert counts["accounts"] >= 5
            assert counts["holdings"] >= 6
            assert counts["snapshots"] >= 10
            assert counts["asset_rates"] == 4

            # Single initial commit: head_commit_id == 1, commit_count == 1.
            commits = session.scalars(select(LedgerCommit)).all()
            assert len(commits) == 1
            assert commits[0].id == 1
            assert commits[0].actor == "seed"

            # Verify required assets exist.
            assets = {a.name: a for a in session.scalars(select(Asset)).all()}
            assert assets["US Dollar"].symbol == "USD"
            assert assets["Euro"].symbol == "EUR"
            assert assets["Vanguard Total Stock Market ETF"].symbol == "VTI"
            assert assets["123 Main St"].symbol is None

            # Settings: timezone + base_asset_id pointing at US Dollar; no legacy currency.
            settings_rows = {
                s.key: s.value for s in session.scalars(select(AppSetting)).all()
            }
            assert settings_rows == {
                "timezone": "America/Los_Angeles",
                "base_asset_id": str(assets["US Dollar"].id),
            }

            # Asset rates: VTI and 123 Main St quoted in USD at two points in time each (no EUR rate).
            rates = session.scalars(
                select(AssetRate).order_by(AssetRate.asset_id, AssetRate.as_of)
            ).all()
            eur_id = assets["Euro"].id
            assert all(
                r.asset_id != eur_id and r.quote_asset_id != eur_id for r in rates
            )
            usd_id = assets["US Dollar"].id
            vti_id = assets["Vanguard Total Stock Market ETF"].id
            house_id = assets["123 Main St"].id
            assert [(r.asset_id, r.quote_asset_id, r.as_of, r.rate) for r in rates] == [
                (vti_id, usd_id, "2026-11-15T12:00:00Z", "285"),
                (vti_id, usd_id, "2026-12-15T12:00:00Z", "295"),
                (house_id, usd_id, "2026-06-01T12:00:00Z", "640000"),
                (house_id, usd_id, "2026-12-15T12:00:00Z", "650000"),
            ]
            for r in rates:
                assert r.source == "manual"
                assert assets["US Dollar"].created_at <= r.created_at

            # Verify temporal consistency across all seeded entities.
            for a in assets.values():
                assert a.created_at <= a.updated_at

            accounts = session.scalars(select(Account)).all()
            accounts_by_id = {a.id: a for a in accounts}
            active = [a for a in accounts if a.status == "active"]
            archived = [a for a in accounts if a.status == "archived"]
            assert len(active) >= 4
            assert len(archived) >= 1
            for a in accounts:
                assert a.created_at <= a.updated_at
            for a in archived:
                assert a.archived_at is not None
                assert a.created_at <= a.archived_at

            holdings = session.scalars(select(Holding)).all()
            for h in holdings:
                parent_acct = accounts_by_id[h.account_id]
                assert parent_acct.created_at <= h.created_at
                assert h.created_at <= h.updated_at
                snaps = session.scalars(
                    select(HoldingSnapshot)
                    .where(HoldingSnapshot.holding_id == h.id)
                    .order_by(HoldingSnapshot.as_of.desc(), HoldingSnapshot.id.desc())
                ).all()
                assert len(snaps) >= 1
                for s in snaps:
                    assert h.created_at <= s.created_at
                    assert h.created_at <= s.as_of
                latest = snaps[0]
                assert h.quantity == latest.quantity
                assert h.as_of == latest.as_of

            # Idempotent second run.
            second = seed_database(session, settings, profile="realistic")
            assert second == {"skipped": 1}
            assert len(session.scalars(select(LedgerCommit)).all()) == 1
    finally:
        engine.dispose()


def test_seed_empty_creates_zero_rows_and_zero_commits(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'seed_empty.db'}"
    settings = Settings(database_url=db_url)
    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        factory = build_session_factory(engine)
        with factory() as session:
            counts = seed_database(session, settings, profile="empty")
            assert counts == {
                "settings": 0,
                "assets": 0,
                "accounts": 0,
                "holdings": 0,
                "snapshots": 0,
                "asset_rates": 0,
                "category_groups": 0,
                "categories": 0,
                "tags": 0,
                "transactions": 0,
                "transaction_tags": 0,
            }
            assert session.scalars(select(LedgerCommit)).all() == []
            assert session.scalars(select(Asset)).all() == []
            assert session.scalars(select(Account)).all() == []
            assert session.scalars(select(Holding)).all() == []
            assert session.scalars(select(HoldingSnapshot)).all() == []
            assert session.scalars(select(AssetRate)).all() == []
            assert session.scalars(select(AppSetting)).all() == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Base reporting asset setting (base_asset_id)
# ---------------------------------------------------------------------------


def _commit_count(client: SyncAsgiClient) -> int:
    return int(client.get("/api/health").json()["commit_count"])


def _create_asset(client: SyncAsgiClient, name: str, symbol: str | None) -> int:
    resp = client.post("/api/assets", json={"name": name, "symbol": symbol})
    assert resp.status_code == 201
    return int(resp.json()["id"])


def test_base_asset_id_setting_validation_canonicalization_and_noops(
    api_client: SyncAsgiClient,
) -> None:
    assert api_client.get("/api/settings").json() == []
    usd_id = _create_asset(api_client, "US Dollar", "USD")
    eur_id = _create_asset(api_client, "Euro", "EUR")
    commits = _commit_count(api_client)

    for bad in (
        "USD",
        "0",
        "000",
        "-1",
        "1.5",
        "+1",
        "1_0",
        "",
        "   ",
        "1 2",
        "\u0661",
    ):
        resp = api_client.put("/api/settings/base_asset_id", json={"value": bad})
        assert resp.status_code == 422, bad
    for unknown in ("99999", str(MAX_INT64), str(MAX_INT64 + 1), "9" * 200):
        resp = api_client.put("/api/settings/base_asset_id", json={"value": unknown})
        assert resp.status_code == 404, unknown
    assert _commit_count(api_client) == commits
    assert api_client.get("/api/settings").json() == []

    # Leading zeros and surrounding whitespace canonicalize; the change is one commit.
    created = api_client.put(
        "/api/settings/base_asset_id",
        json={"value": f" 00{usd_id} ", "reason": "Pick USD"},
    )
    assert created.status_code == 200
    assert created.json() == {"key": "base_asset_id", "value": str(usd_id)}
    assert _commit_count(api_client) == commits + 1
    head = api_client.get("/api/history/commits?limit=1").json()[0]
    assert head["actor"] == "user"
    assert head["reason"] == "Pick USD"
    assert [(p["table_name"], p["op"]) for p in head["patches"]] == [
        ("app_setting", "insert")
    ]

    # Re-sending the same canonical value (in any spelling) writes nothing.
    for same in (str(usd_id), f"0{usd_id}", f"  {usd_id}"):
        resp = api_client.put("/api/settings/base_asset_id", json={"value": same})
        assert resp.status_code == 200
        assert resp.json() == {"key": "base_asset_id", "value": str(usd_id)}
    assert _commit_count(api_client) == commits + 1

    switched = api_client.put(
        "/api/settings/base_asset_id", json={"value": str(eur_id)}
    )
    assert switched.status_code == 200
    assert _commit_count(api_client) == commits + 2
    patch = api_client.get("/api/history/commits?limit=1").json()[0]["patches"][0]
    assert patch["diff"]["value"] == {"old": str(usd_id), "new": str(eur_id)}
    assert api_client.get("/api/settings").json() == [
        {"key": "base_asset_id", "value": str(eur_id)}
    ]

    # Other keys keep free-form values, record changes, and skip no-op commits.
    assert (
        api_client.put("/api/settings/timezone", json={"value": "UTC"}).status_code
        == 200
    )
    assert _commit_count(api_client) == commits + 3
    assert (
        api_client.put("/api/settings/timezone", json={"value": "UTC"}).status_code
        == 200
    )
    assert _commit_count(api_client) == commits + 3
    assert api_client.put("/api/settings/%20", json={"value": "x"}).status_code == 400


# ---------------------------------------------------------------------------
# Asset rate history: POST / GET / DELETE /api/assets/{asset_id}/rates
# ---------------------------------------------------------------------------


def test_asset_rate_create_validation_and_quote_resolution(
    api_client: SyncAsgiClient,
) -> None:
    usd_id = _create_asset(api_client, "US Dollar", "USD")
    eur_id = _create_asset(api_client, "Euro", "EUR")
    vti_id = _create_asset(api_client, "VTI", "VTI")
    commits = _commit_count(api_client)

    # Omitted quote with no base_asset_id configured -> 422.
    no_base = api_client.post(f"/api/assets/{vti_id}/rates", json={"rate": "285"})
    assert no_base.status_code == 422
    assert _commit_count(api_client) == commits

    api_client.put("/api/settings/base_asset_id", json={"value": str(usd_id)})
    commits = _commit_count(api_client)

    created = api_client.post(
        f"/api/assets/{vti_id}/rates",
        json={
            "rate": " 295.50 ",
            "as_of": "2026-12-15T04:00:00.900-08:00",
            "note": "  December close  ",
        },
    )
    assert created.status_code == 201
    rate = created.json()
    assert set(rate) == RATE_OUT_KEYS
    assert rate["asset_id"] == vti_id
    assert rate["quote_asset_id"] == usd_id
    assert rate["rate"] == "295.5"
    assert rate["as_of"] == "2026-12-15T12:00:00Z"
    assert rate["source"] == "manual"
    assert rate["note"] == "December close"
    assert _commit_count(api_client) == commits + 1
    head = api_client.get("/api/history/commits?limit=1").json()[0]
    assert head["reason"] == "Record asset rate"
    assert [(p["table_name"], p["op"]) for p in head["patches"]] == [
        ("asset_rate", "insert")
    ]

    # Defaults: as_of = server now (whole-second UTC), blank note -> null, explicit quote.
    defaulted = api_client.post(
        f"/api/assets/{vti_id}/rates",
        json={
            "rate": "0.00",
            "quote_asset_id": eur_id,
            "note": "   ",
            "reason": " Record EUR quote ",
        },
    ).json()
    assert defaulted["quote_asset_id"] == eur_id
    assert defaulted["rate"] == "0"
    assert defaulted["note"] is None
    assert normalize_utc_timestamp(defaulted["as_of"]) == defaulted["as_of"]
    assert defaulted["created_at"] == defaulted["as_of"]
    assert (
        api_client.get("/api/history/commits?limit=1").json()[0]["reason"]
        == "Record EUR quote"
    )
    commits = _commit_count(api_client)

    # Explicit null quote resolves from base_asset_id as well.
    null_quote = api_client.post(
        f"/api/assets/{eur_id}/rates", json={"rate": "1.08", "quote_asset_id": None}
    )
    assert null_quote.status_code == 201
    assert null_quote.json()["quote_asset_id"] == usd_id
    commits += 1

    # Self-rates (explicit, or resolved via base_asset_id) -> 422.
    assert (
        api_client.post(f"/api/assets/{usd_id}/rates", json={"rate": "1"}).status_code
        == 422
    )
    assert (
        api_client.post(
            f"/api/assets/{vti_id}/rates", json={"rate": "1", "quote_asset_id": vti_id}
        ).status_code
        == 422
    )

    # Unknown or out-of-int64 asset / quote -> 404.
    for huge in (99999, MAX_INT64 + 1, MIN_INT64 - 1, 10**30):
        assert (
            api_client.post(f"/api/assets/{huge}/rates", json={"rate": "1"}).status_code
            == 404
        )
        assert (
            api_client.post(
                f"/api/assets/{vti_id}/rates",
                json={"rate": "1", "quote_asset_id": huge},
            ).status_code
            == 404
        )

    # Invalid bodies -> 422.
    bad_bodies: list[dict[str, Any]] = [
        {"rate": bad_rate}
        for bad_rate in (
            "-0",
            "-0.00",
            "-1",
            "",
            "abc",
            "NaN",
            "Infinity",
            "1_0",
            "1e-19",
            "1" + "0" * 38,
            "0." + "0" * 80,
            1,
            1.5,
            True,
            None,
        )
    ]
    bad_bodies += [
        {},
        {"rate": "1", "as_of": "2026-12-15T12:00:00"},
        {"rate": "1", "as_of": "not-a-time"},
        {"rate": "1", "as_of": "9999-12-31T23:59:59-08:00"},
        {"rate": "1", "quote_asset_id": str(usd_id)},
        {"rate": "1", "quote_asset_id": True},
        {"rate": "1", "note": "x" * 501},
        {"rate": "1", "reason": "   "},
        {"rate": "1", "reason": "x" * 201},
        {"rate": "1", "market_value_cents": 100},
    ]
    for body in bad_bodies:
        resp = api_client.post(f"/api/assets/{vti_id}/rates", json=body)
        assert resp.status_code == 422, body

    assert _commit_count(api_client) == commits


def test_asset_rate_listing_filters_and_deletion(api_client: SyncAsgiClient) -> None:
    usd_id = _create_asset(api_client, "US Dollar", "USD")
    eur_id = _create_asset(api_client, "Euro", "EUR")
    vti_id = _create_asset(api_client, "VTI", "VTI")
    house_id = _create_asset(api_client, "123 Main St", None)
    api_client.put("/api/settings/base_asset_id", json={"value": str(usd_id)})

    def _post(asset_id: int, rate: str, as_of: str, **extra: Any) -> int:
        resp = api_client.post(
            f"/api/assets/{asset_id}/rates",
            json={"rate": rate, "as_of": as_of, **extra},
        )
        assert resp.status_code == 201
        return int(resp.json()["id"])

    r_nov = _post(vti_id, "285", "2026-11-15T12:00:00Z")
    r_dec = _post(vti_id, "295", "2026-12-15T12:00:00Z")
    r_dec_tie = _post(vti_id, "296", "2026-12-15T12:00:00Z")
    r_eur = _post(vti_id, "270", "2026-12-01T12:00:00Z", quote_asset_id=eur_id)
    r_old = _post(vti_id, "250", "2026-10-01T12:00:00Z")
    r_house = _post(house_id, "650000", "2026-12-15T12:00:00Z")

    def _ids(**params: Any) -> list[int]:
        resp = api_client.get(f"/api/assets/{vti_id}/rates", params=params)
        assert resp.status_code == 200
        return [r["id"] for r in resp.json()]

    # Newest first by (as_of DESC, id DESC), across quote assets unless filtered.
    assert _ids() == [r_dec_tie, r_dec, r_eur, r_nov, r_old]
    assert _ids(quote_asset_id=usd_id) == [r_dec_tie, r_dec, r_nov, r_old]
    assert _ids(quote_asset_id=eur_id) == [r_eur]
    assert _ids(start="2026-11-15T12:00:00Z", end="2026-12-01T12:00:00Z") == [
        r_eur,
        r_nov,
    ]
    assert _ids(start="2026-11-15T04:00:00-08:00", end="2026-11-15T12:00:00Z") == [
        r_nov
    ]
    assert _ids(limit=2) == [r_dec_tie, r_dec]
    assert api_client.get(f"/api/assets/{eur_id}/rates").json() == []

    for bad_params in (
        {"start": "2026-12-15T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
        {"start": ""},
        {"end": "2026-12-01"},
        {"start": "2026-12-01T00:00:00"},
        {"limit": 0},
        {"limit": 501},
        {"quote_asset_id": "abc"},
    ):
        resp = api_client.get(f"/api/assets/{vti_id}/rates", params=bad_params)
        assert resp.status_code == 422, bad_params
    for huge in (99999, MAX_INT64 + 1, 10**30):
        assert api_client.get(f"/api/assets/{huge}/rates").status_code == 404
        assert (
            api_client.get(
                f"/api/assets/{vti_id}/rates", params={"quote_asset_id": huge}
            ).status_code
            == 404
        )

    commits = _commit_count(api_client)
    for bad_reason in ("   ", "x" * 201):
        resp = api_client.delete(
            f"/api/assets/{vti_id}/rates/{r_dec}", params={"reason": bad_reason}
        )
        assert resp.status_code == 422
    # A rate is only addressable under its own asset.
    assert api_client.delete(f"/api/assets/{house_id}/rates/{r_dec}").status_code == 404
    assert api_client.delete(f"/api/assets/{vti_id}/rates/{r_house}").status_code == 404
    for huge in (99999, MAX_INT64 + 1, 10**30):
        assert (
            api_client.delete(f"/api/assets/{vti_id}/rates/{huge}").status_code == 404
        )
        assert api_client.delete(f"/api/assets/{huge}/rates/{r_dec}").status_code == 404
    assert _commit_count(api_client) == commits

    deleted = api_client.delete(f"/api/assets/{vti_id}/rates/{r_dec}")
    assert deleted.status_code == 204
    assert deleted.content == b""
    head = api_client.get("/api/history/commits?limit=1").json()[0]
    assert head["reason"] == "Delete asset rate"
    assert [(p["table_name"], p["op"], p["row_pk"]) for p in head["patches"]] == [
        ("asset_rate", "delete", str(r_dec))
    ]
    custom = api_client.delete(
        f"/api/assets/{vti_id}/rates/{r_old}", params={"reason": "  Bad print  "}
    )
    assert custom.status_code == 204
    assert api_client.get("/api/history/commits?limit=1").json()[0]["reason"] == (
        "Bad print"
    )
    assert api_client.delete(f"/api/assets/{vti_id}/rates/{r_dec}").status_code == 404
    assert _ids() == [r_dec_tie, r_eur, r_nov]
    assert _commit_count(api_client) == commits + 2


# ---------------------------------------------------------------------------
# Effective / latest rate lookup: GET /api/asset-rates/latest
# ---------------------------------------------------------------------------


def test_latest_asset_rates_identity_cutoffs_and_deletion_fallback(
    api_client: SyncAsgiClient,
) -> None:
    usd_id = _create_asset(api_client, "US Dollar", "USD")
    eur_id = _create_asset(api_client, "Euro", "EUR")
    vti_id = _create_asset(api_client, "VTI", "VTI")
    alpha_b = _create_asset(api_client, "Alpha", None)
    alpha_a = _create_asset(api_client, "Alpha", None)
    catalog_order = [a["id"] for a in api_client.get("/api/assets").json()]
    assert catalog_order == [alpha_b, alpha_a, eur_id, usd_id, vti_id]

    # No base_asset_id and no explicit quote -> 422; unknown quote -> 404.
    assert api_client.get("/api/asset-rates/latest").status_code == 422
    for huge in (99999, MAX_INT64 + 1, 10**30):
        assert (
            api_client.get(
                "/api/asset-rates/latest", params={"quote_asset_id": huge}
            ).status_code
            == 404
        )

    api_client.put("/api/settings/base_asset_id", json={"value": str(usd_id)})

    def _latest(**params: Any) -> dict[int, dict[str, Any]]:
        resp = api_client.get("/api/asset-rates/latest", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert [e["asset_id"] for e in body] == catalog_order
        return {e["asset_id"]: e for e in body}

    def _post(asset_id: int, rate: str, as_of: str, **extra: Any) -> int:
        resp = api_client.post(
            f"/api/assets/{asset_id}/rates",
            json={"rate": rate, "as_of": as_of, **extra},
        )
        assert resp.status_code == 201
        return int(resp.json()["id"])

    empty = _latest()
    assert empty[usd_id] == {
        "asset_id": usd_id,
        "quote_asset_id": usd_id,
        "rate": "1",
        "as_of": None,
        "source": "identity",
        "is_identity": True,
    }
    assert empty[vti_id] == {
        "asset_id": vti_id,
        "quote_asset_id": usd_id,
        "rate": None,
        "as_of": None,
        "source": None,
        "is_identity": False,
    }

    r_nov = _post(vti_id, "285", "2026-11-15T12:00:00Z")
    r_dec = _post(vti_id, "295", "2026-12-15T12:00:00Z")
    r_dec_tie = _post(vti_id, "296", "2026-12-15T12:00:00Z")
    _post(vti_id, "270", "2026-12-20T12:00:00Z", quote_asset_id=eur_id)
    _post(eur_id, "1.08", "2026-12-01T12:00:00Z")
    commits = _commit_count(api_client)

    latest = _latest()
    assert latest[vti_id] == {
        "asset_id": vti_id,
        "quote_asset_id": usd_id,
        "rate": "296",
        "as_of": "2026-12-15T12:00:00Z",
        "source": "manual",
        "is_identity": False,
    }
    assert latest[eur_id]["rate"] == "1.08"
    assert latest[alpha_a]["rate"] is None
    assert latest[usd_id]["is_identity"] is True

    # as_of cutoff is inclusive and normalized to UTC.
    assert _latest(as_of="2026-11-15T12:00:00Z")[vti_id]["rate"] == "285"
    assert _latest(as_of="2026-11-15T04:00:00-08:00")[vti_id]["rate"] == "285"
    before = _latest(as_of="2026-11-15T11:59:59Z")
    assert before[vti_id]["rate"] is None
    assert before[vti_id]["as_of"] is None
    assert before[usd_id]["rate"] == "1"
    mid = _latest(as_of="2026-12-10T00:00:00Z")
    assert (mid[vti_id]["rate"], mid[eur_id]["rate"]) == ("285", "1.08")
    for bad in ("2026-11-15", "2026-11-15T12:00:00", "", "nope"):
        assert (
            api_client.get("/api/asset-rates/latest", params={"as_of": bad}).status_code
            == 422
        )

    # Explicit quote asset overrides base_asset_id; only direct rates are used.
    in_eur = _latest(quote_asset_id=eur_id)
    assert in_eur[eur_id]["is_identity"] is True
    assert in_eur[vti_id]["rate"] == "270"
    assert in_eur[vti_id]["quote_asset_id"] == eur_id
    assert in_eur[usd_id]["rate"] is None

    # Deleting the latest rate immediately falls back to the previous one, then to null.
    expected_after_delete = (
        (r_dec_tie, "295"),
        (r_dec, "285"),
        (r_nov, None),
    )
    for rate_id, expected in expected_after_delete:
        resp = api_client.delete(f"/api/assets/{vti_id}/rates/{rate_id}")
        assert resp.status_code == 204
        assert _latest()[vti_id]["rate"] == expected
    assert _commit_count(api_client) == commits + 3


# ---------------------------------------------------------------------------
# System unknown placeholder asset & holding asset editing (PR #11)
# ---------------------------------------------------------------------------


def test_unknown_asset_db_constraints_and_helper(db_session: Session) -> None:
    now = "2026-12-17T08:00:00Z"

    # Helper requires caller-owned ledger_commit (never nests or bypasses triggers).
    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        get_or_create_unknown_asset(db_session, now=now)
    db_session.rollback()

    # CheckConstraint rejects is_unknown=True with non-null symbol.
    with (
        pytest.raises(IntegrityError, match="ck_asset_unknown_no_symbol"),
        ledger_commit(db_session, actor="test", reason="Unknown with symbol"),
    ):
        db_session.add(
            Asset(
                name="Bad Unknown",
                symbol="UNK",
                is_unknown=True,
                created_at=now,
                updated_at=now,
            )
        )

    # Helper creates singleton inside caller-owned commit and is idempotent within & across commits.
    with ledger_commit(db_session, actor="sync", reason="Import holding"):
        first = get_or_create_unknown_asset(db_session, now=now)
        second = get_or_create_unknown_asset(db_session, now="2026-12-18T00:00:00Z")
        assert first.id == second.id
        assert first.name == "Unknown Currency"
        assert first.symbol is None
        assert first.is_unknown is True
        assert first.notes is None
        assert first.created_at == now
        assert first.updated_at == now

    commits_after_create = db_session.scalar(
        select(LedgerCommit.id).order_by(LedgerCommit.id.desc())
    )
    assert commits_after_create == 1

    # Outside a commit, calling get_or_create_unknown_asset when it exists returns it with no write.
    reused = get_or_create_unknown_asset(db_session, now="2026-12-19T00:00:00Z")
    assert reused.id == first.id
    assert reused.created_at == now

    # Partial unique index rejects a second is_unknown=True row.
    with (
        pytest.raises(
            IntegrityError, match="UNIQUE constraint failed: asset.is_unknown"
        ),
        ledger_commit(db_session, actor="test", reason="Duplicate unknown"),
    ):
        db_session.add(
            Asset(
                name="Another Unknown",
                symbol=None,
                is_unknown=True,
                created_at=now,
                updated_at=now,
            )
        )

    # Multiple normal NULL-symbol assets remain valid.
    with ledger_commit(db_session, actor="test", reason="Normal null symbol assets"):
        db_session.add_all(
            [
                Asset(name="Home A", symbol=None, created_at=now, updated_at=now),
                Asset(name="Home B", symbol=None, created_at=now, updated_at=now),
            ]
        )


def test_ensure_unknown_asset_handles_concurrent_creation_without_empty_commit(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "race_unknown.db"
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        factory = build_session_factory(engine)
        raced = False

        with factory() as session:
            conn = session.connection()

            def insert_before_commit(
                _conn: Any, _cursor: Any, stmt: str, *_args: Any
            ) -> None:
                nonlocal raced
                if raced or "_ledger_active_commit" not in stmt:
                    return
                raced = True
                with factory() as other:
                    _, created_other = ensure_unknown_asset(other)
                    assert created_other is True

            event.listen(conn, "before_cursor_execute", insert_before_commit)
            try:
                asset, created = ensure_unknown_asset(session)
            finally:
                event.remove(conn, "before_cursor_execute", insert_before_commit)

            assert raced is True
            assert created is False
            assert asset.is_unknown is True
            assert (
                session.scalar(select(LedgerCommit.id).order_by(LedgerCommit.id.desc()))
                == 1
            )
    finally:
        engine.dispose()


def test_unknown_asset_http_lifecycle_listing_and_guards(
    api_client: SyncAsgiClient, tmp_path: Path
) -> None:
    alpha = api_client.post(
        "/api/assets", json={"name": "Alpha Asset", "symbol": "ALP"}
    ).json()
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    zebra = api_client.post(
        "/api/assets", json={"name": "Zebra Asset", "symbol": None}
    ).json()
    assert set(usd) == ASSET_OUT_KEYS
    assert usd["is_unknown"] is False

    # POST /api/assets and PATCH /api/assets/{id} reject is_unknown with 422.
    bad_create = api_client.post(
        "/api/assets", json={"name": "Sneaky", "is_unknown": True}
    )
    assert bad_create.status_code == 422
    assert _extra_forbidden_fields(bad_create) == ["is_unknown"]

    bad_patch = api_client.patch(f"/api/assets/{usd['id']}", json={"is_unknown": True})
    assert bad_patch.status_code == 422
    assert _extra_forbidden_fields(bad_patch) == ["is_unknown"]

    # POST /api/assets/unknown rejects invalid payloads without committing.
    commits_before = _commit_count(api_client)
    for bad_body in (
        {"extra": 1},
        {"reason": "   "},
        {"reason": None},
        {"reason": 123},
        {"reason": "x" * 201},
    ):
        assert api_client.post("/api/assets/unknown", json=bad_body).status_code == 422
    assert _commit_count(api_client) == commits_before
    assert api_client.get("/api/assets", params={"include_unknown": True}).json() == [
        alpha,
        usd,
        zebra,
    ]

    # First call (omitted body) -> 201 Created, default reason, exact AssetOut shape.
    r_create = api_client.post("/api/assets/unknown")
    assert r_create.status_code == 201
    unknown = r_create.json()
    assert set(unknown) == ASSET_OUT_KEYS
    assert unknown["name"] == "Unknown Currency"
    assert unknown["symbol"] is None
    assert unknown["is_unknown"] is True
    assert unknown["notes"] is None
    assert unknown["created_at"].endswith("Z")
    assert _commit_count(api_client) == commits_before + 1
    assert (
        api_client.get("/api/history/commits?limit=1").json()[0]["reason"]
        == "Ensure unknown currency asset"
    )

    # Subsequent calls (omitted body, {}, custom reason) -> 200 OK, zero new commits.
    commits_after_create = _commit_count(api_client)
    for kwargs in ({}, {"json": {}}, {"json": {"reason": "Already exists"}}):
        r_again = api_client.post("/api/assets/unknown", **kwargs)
        assert r_again.status_code == 200
        assert r_again.json() == unknown
    assert _commit_count(api_client) == commits_after_create

    # Also verify custom reason and {} on first creation against fresh apps.
    for idx, (body, expected_reason) in enumerate(
        [
            ({}, "Ensure unknown currency asset"),
            ({"reason": "  CSV import  "}, "CSV import"),
        ]
    ):
        fresh_app = create_app(
            Settings(database_url=f"sqlite:///{tmp_path / f'unk_{idx}.db'}")
        )
        with SyncAsgiClient(fresh_app) as fresh_client:
            resp = fresh_client.post("/api/assets/unknown", json=body)
            assert resp.status_code == 201
            assert resp.json()["is_unknown"] is True
            assert (
                fresh_client.get("/api/history/commits?limit=1").json()[0]["reason"]
                == expected_reason
            )

    # GET /api/assets excludes unknown by default (while preserving 0-holding real assets).
    default_assets = api_client.get("/api/assets").json()
    assert [a["id"] for a in default_assets] == [alpha["id"], usd["id"], zebra["id"]]
    explicit_false = api_client.get(
        "/api/assets", params={"include_unknown": False}
    ).json()
    assert explicit_false == default_assets

    # include_unknown=true returns all assets in (name ASC, id ASC) order (SQLite BINARY collation).
    all_assets = api_client.get("/api/assets", params={"include_unknown": True}).json()
    assert [a["name"] for a in all_assets] == [
        "Alpha Asset",
        "US Dollar",
        "Unknown Currency",
        "Zebra Asset",
    ]
    assert [a["is_unknown"] for a in all_assets] == [False, False, True, False]

    # GET /api/assets/{unknown_id} returns 200; out-of-int64 returns 404.
    r_get = api_client.get(f"/api/assets/{unknown['id']}")
    assert r_get.status_code == 200
    assert r_get.json() == unknown
    assert api_client.get(f"/api/assets/{MAX_INT64 + 1}").status_code == 404
    assert api_client.get(f"/api/assets/{MIN_INT64 - 1}").status_code == 404

    # PATCH /api/assets/{unknown_id} is immutable -> 409 Conflict, 0 commits (even on no-op).
    commits_before_patch = _commit_count(api_client)
    for payload in (
        {},
        {"name": "Unknown Currency"},
        {"name": "Renamed"},
        {"symbol": "UNK"},
        {"notes": "Cannot edit"},
    ):
        assert (
            api_client.patch(f"/api/assets/{unknown['id']}", json=payload).status_code
            == 409
        )
    assert (
        api_client.patch(
            f"/api/assets/{unknown['id']}", json={"name": None}
        ).status_code
        == 422
    )
    assert _commit_count(api_client) == commits_before_patch

    # Set USD as base_asset_id, then verify every unknown-asset guard returns 422 with 0 commits.
    assert (
        api_client.put(
            "/api/settings/base_asset_id", json={"value": str(usd["id"])}
        ).status_code
        == 200
    )
    commits_before_guards = _commit_count(api_client)

    # PUT /api/settings/base_asset_id rejects unknown (including padded strings).
    for raw_val in (str(unknown["id"]), f" 00{unknown['id']} "):
        assert (
            api_client.put(
                "/api/settings/base_asset_id", json={"value": raw_val}
            ).status_code
            == 422
        )

    # POST /api/assets/{id}/rates rejects unknown as asset_id or quote_asset_id.
    assert (
        api_client.post(
            f"/api/assets/{unknown['id']}/rates", json={"rate": "1.5"}
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            f"/api/assets/{unknown['id']}/rates",
            json={"rate": "1.5", "quote_asset_id": usd["id"]},
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            f"/api/assets/{unknown['id']}/rates",
            json={"rate": "1.5", "quote_asset_id": unknown["id"]},
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            f"/api/assets/{usd['id']}/rates",
            json={"rate": "1.5", "quote_asset_id": unknown["id"]},
        ).status_code
        == 422
    )

    # GET /api/asset-rates/latest excludes unknown and rejects unknown quote_asset_id.
    latest_rates = api_client.get("/api/asset-rates/latest")
    assert latest_rates.status_code == 200
    assert [r["asset_id"] for r in latest_rates.json()] == [
        alpha["id"],
        usd["id"],
        zebra["id"],
    ]
    assert (
        api_client.get(
            "/api/asset-rates/latest", params={"quote_asset_id": unknown["id"]}
        ).status_code
        == 422
    )

    # GET /api/funds/evaluation rejects unknown quote_asset_id and surfaces unknown_asset_ids.
    assert (
        api_client.get(
            "/api/funds/evaluation", params={"quote_asset_id": unknown["id"]}
        ).status_code
        == 422
    )
    eval_resp = api_client.get("/api/funds/evaluation")
    assert eval_resp.status_code == 200
    assert eval_resp.json()["unallocated"]["unknown_asset_ids"] == []
    assert _commit_count(api_client) == commits_before_guards

    # PUT allocation-rules on accounts and pools rejects unknown asset_id in asset & fixed rules.
    acct = api_client.post("/api/accounts", json={"name": "Checking"}).json()
    pool = api_client.post("/api/allocation-pools", json={"name": "Hub"}).json()
    fund = api_client.post("/api/funds", json={"name": "Reserve"}).json()
    commits_before_rules = _commit_count(api_client)

    for url in (
        f"/api/accounts/{acct['id']}/allocation-rules",
        f"/api/allocation-pools/{pool['id']}/allocation-rules",
    ):
        for bad_rule in (
            {
                "rule_kind": "asset",
                "asset_id": unknown["id"],
                "target_fund_id": fund["id"],
            },
            {
                "rule_kind": "fixed",
                "asset_id": unknown["id"],
                "quantity": "10",
                "target_fund_id": fund["id"],
            },
        ):
            assert api_client.put(url, json={"rules": [bad_rule]}).status_code == 422
    assert _commit_count(api_client) == commits_before_rules


def test_holding_asset_editing_preserves_snapshots_and_enforces_guards(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    eur = api_client.post("/api/assets", json={"name": "Euro", "symbol": "EUR"}).json()
    vti = api_client.post("/api/assets", json={"name": "VTI", "symbol": "VTI"}).json()
    unknown = api_client.post("/api/assets/unknown").json()

    # POST /api/accounts accepts unknown asset in initial_holdings.
    acct1 = api_client.post(
        "/api/accounts",
        json={
            "name": "Brokerage",
            "initial_holdings": [
                {
                    "asset_id": unknown["id"],
                    "quantity": "100",
                    "as_of": "2026-12-01T12:00:00Z",
                    "notes": "Imported position",
                    "note": "Initial import",
                }
            ],
        },
    ).json()
    assert len(acct1["holdings"]) == 1
    holding = acct1["holdings"][0]
    assert set(holding["asset"]) == ASSET_OUT_KEYS
    assert holding["asset"] == unknown
    assert holding["asset"]["is_unknown"] is True

    # Add a second snapshot so we can verify full snapshot history preservation.
    s2 = api_client.post(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots",
        json={"quantity": "150", "as_of": "2026-12-10T12:00:00Z", "note": "Follow-up"},
    )
    assert s2.status_code == 201
    snaps_before = api_client.get(
        f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
    ).json()
    assert len(snaps_before) == 2

    # POST /api/accounts/{id}/holdings also accepts unknown asset.
    acct2 = api_client.post("/api/accounts", json={"name": "Checking"}).json()
    h2_resp = api_client.post(
        f"/api/accounts/{acct2['id']}/holdings",
        json={"asset_id": unknown["id"], "quantity": "25"},
    )
    assert h2_resp.status_code == 201
    h2 = h2_resp.json()
    assert h2["asset"]["is_unknown"] is True

    # Invalid asset_id payloads -> 422, 0 commits.
    commits_before = _commit_count(api_client)
    url = f"/api/accounts/{acct1['id']}/holdings/{holding['id']}"
    for bad in (
        {"asset_id": None},
        {"asset_id": str(usd["id"])},
        {"asset_id": True},
        {"asset_id": 1.5},
    ):
        assert api_client.patch(url, json=bad).status_code == 422

    # Missing or out-of-int64 account_id, holding_id, or asset_id -> 404, 0 commits.
    for bad_url, payload in (
        (url, {"asset_id": 99999}),
        (url, {"asset_id": MAX_INT64 + 1}),
        (url, {"asset_id": MIN_INT64 - 1}),
        (
            f"/api/accounts/{MAX_INT64 + 1}/holdings/{holding['id']}",
            {"asset_id": eur["id"]},
        ),
        (
            f"/api/accounts/{acct1['id']}/holdings/{MAX_INT64 + 1}",
            {"asset_id": eur["id"]},
        ),
        (
            f"/api/accounts/{acct2['id']}/holdings/{holding['id']}",
            {"asset_id": eur["id"]},
        ),
    ):
        assert api_client.patch(bad_url, json=payload).status_code == 404

    # No-op patch with current asset_id (and unchanged notes) -> 200, 0 commits.
    noop1 = api_client.patch(url, json={"asset_id": unknown["id"]})
    assert noop1.status_code == 200
    assert noop1.json()["asset"] == unknown
    assert noop1.json()["notes"] == "Imported position"
    noop2 = api_client.patch(
        url, json={"asset_id": unknown["id"], "notes": "Imported position"}
    )
    assert noop2.status_code == 200
    assert noop2.json()["updated_at"] == noop1.json()["updated_at"]
    assert _commit_count(api_client) == commits_before

    # Edit asset_id alone: unknown -> EUR; preserves holding.id, quantity, as_of, notes, snapshots.
    r_eur = api_client.patch(
        url, json={"asset_id": eur["id"], "reason": "Assign Euro asset"}
    )
    assert r_eur.status_code == 200
    edited = r_eur.json()
    assert edited["id"] == holding["id"]
    assert edited["asset"] == eur
    assert edited["asset"]["is_unknown"] is False
    assert edited["quantity"] == "150"
    assert edited["as_of"] == "2026-12-10T12:00:00Z"
    assert edited["notes"] == "Imported position"
    assert _commit_count(api_client) == commits_before + 1
    latest_commit = api_client.get("/api/history/commits?limit=1").json()[0]
    assert latest_commit["reason"] == "Assign Euro asset"
    assert [p["table_name"] for p in latest_commit["patches"]] == ["holding"]
    assert latest_commit["patches"][0]["diff"]["asset_id"] == {
        "old": unknown["id"],
        "new": eur["id"],
    }
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
        ).json()
        == snaps_before
    )

    # Edit asset_id and notes together: EUR -> VTI + updated notes in 1 commit.
    r_vti = api_client.patch(
        url,
        json={"asset_id": vti["id"], "notes": "Verified ETF", "reason": "Fix to VTI"},
    )
    assert r_vti.status_code == 200
    assert r_vti.json()["asset"] == vti
    assert r_vti.json()["notes"] == "Verified ETF"
    assert _commit_count(api_client) == commits_before + 2
    assert (
        api_client.get(
            f"/api/accounts/{acct1['id']}/holdings/{holding['id']}/snapshots"
        ).json()
        == snaps_before
    )

    # Editing holding back to unknown asset is allowed.
    r_back = api_client.patch(url, json={"asset_id": unknown["id"]})
    assert r_back.status_code == 200
    assert r_back.json()["asset"]["is_unknown"] is True

    # Duplicate (account_id, asset_id) on same account -> 409 Conflict, 0 commits.
    assert (
        api_client.post(
            f"/api/accounts/{acct1['id']}/holdings",
            json={"asset_id": usd["id"], "quantity": "10"},
        ).status_code
        == 201
    )
    commits_before_conflict = _commit_count(api_client)
    assert api_client.patch(url, json={"asset_id": usd["id"]}).status_code == 409
    assert _commit_count(api_client) == commits_before_conflict

    # Another account CAN edit its holding to USD.
    r_acct2 = api_client.patch(
        f"/api/accounts/{acct2['id']}/holdings/{h2['id']}",
        json={"asset_id": usd["id"]},
    )
    assert r_acct2.status_code == 200
    assert r_acct2.json()["asset"] == usd

    # Archived account rejects PATCH holding (both changing asset_id and same asset_id) -> 409.
    assert (
        api_client.patch(
            f"/api/accounts/{acct1['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    commits_before_arch = _commit_count(api_client)
    assert api_client.patch(url, json={"asset_id": eur["id"]}).status_code == 409
    assert api_client.patch(url, json={"asset_id": unknown["id"]}).status_code == 409
    assert _commit_count(api_client) == commits_before_arch


def test_seeds_do_not_create_unknown_asset_and_keep_zero_holding_assets(
    tmp_path: Path,
) -> None:
    for profile, expected_commits in (("empty", 0), ("realistic", 1)):
        db_path = tmp_path / f"seed_{profile}.db"
        app = create_app(Settings(database_url=f"sqlite:///{db_path}"))
        with SyncAsgiClient(app) as client:
            with app.state.session_factory() as session:
                seed_database(session, app.state.settings, profile=profile)
            assert client.get("/api/health").json()["commit_count"] == expected_commits
            all_assets = client.get(
                "/api/assets", params={"include_unknown": True}
            ).json()
            assert all(a["is_unknown"] is False for a in all_assets)
            default_assets = client.get("/api/assets").json()
            assert default_assets == all_assets
            if profile == "realistic":
                assert any(a["symbol"] == "EUR" for a in default_assets)
