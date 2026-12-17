"""Comprehensive unit tests for manual assets, accounts, holdings, snapshots, and seeding."""

from __future__ import annotations

import asyncio
import json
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
from sqlalchemy import MetaData, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_ = models.__all__

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"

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

    # Strict bool check for include_in_net_worth.
    assert (
        api_client.post(
            "/api/accounts", json={"name": "Bad Bool", "include_in_net_worth": None}
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            "/api/accounts", json={"name": "Bad Bool", "include_in_net_worth": 1}
        ).status_code
        == 422
    )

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
    for bad_patch in ({"name": None}, {"include_in_net_worth": None}, {"status": None}):
        assert (
            api_client.patch(f"/api/accounts/{acct['id']}", json=bad_patch).status_code
            == 422
        )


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

            # Asset rates: VTI and 123 Main St quoted in USD at two points in time each.
            rates = session.scalars(
                select(AssetRate).order_by(AssetRate.asset_id, AssetRate.as_of)
            ).all()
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
# Alembic 0004: populated 0003 upgrade, downgrade, and re-upgrade
# ---------------------------------------------------------------------------

_HOLDING_COLUMNS = (
    "id, account_id, asset_id, source, quantity, as_of, notes, created_at, updated_at"
)
_SNAPSHOT_COLUMNS = "id, holding_id, quantity, as_of, source, note, created_at"


def _run_alembic(env: dict[str, str], *args: str) -> None:
    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )


def _holding_and_snapshot_rows(session: Session) -> tuple[list[Any], list[Any]]:
    holdings = session.execute(
        text(f"SELECT {_HOLDING_COLUMNS} FROM holding ORDER BY id")
    ).all()
    snapshots = session.execute(
        text(f"SELECT {_SNAPSHOT_COLUMNS} FROM holding_snapshot ORDER BY id")
    ).all()
    return [tuple(r) for r in holdings], [tuple(r) for r in snapshots]


def _insert_rows(
    session: Session,
    table: str,
    rows: list[dict[str, Any]] | list[tuple[Any, ...]],
    *,
    columns: tuple[str, ...] | None = None,
    **shared: Any,
) -> None:
    """Raw INSERT so legacy columns the current ORM models lack can be populated."""
    dict_rows = [
        {**shared, **(dict(zip(columns, row, strict=True)) if columns else row)}
        for row in rows
    ]
    names = list(dict_rows[0])
    session.execute(
        text(
            f'INSERT INTO "{table}" ({", ".join(names)}) '
            f"VALUES ({', '.join(':' + n for n in names)})"
        ),
        dict_rows,
    )


def _latest_patch_after(session: Session, table_name: str) -> dict[str, Any]:
    after_json = session.scalars(
        select(LedgerPatch.after_json)
        .where(LedgerPatch.table_name == table_name)
        .order_by(LedgerPatch.id.desc())
        .limit(1)
    ).one()
    assert after_json is not None
    parsed: dict[str, Any] = json.loads(after_json)
    return parsed


def test_alembic_0004_upgrades_populated_0003_and_downgrades(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'populated_0003.db'}"
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    now = "2026-12-01T12:00:00Z"

    # Genuine 0003 shape: 0002 creates holding tables with valuation columns + CHECKs.
    engine = build_engine(db_url)
    try:
        bootstrap = MetaData()
        for tname in (
            "ledger_commit",
            "ledger_patch",
            "_ledger_active_commit",
            "app_setting",
        ):
            Base.metadata.tables[tname].to_metadata(bootstrap)
        with engine.begin() as conn:
            bootstrap.create_all(conn)
            install_ledger_triggers(conn, bootstrap)
            conn.execute(
                text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO alembic_version VALUES ('0001_initial_schema')")
            )
    finally:
        engine.dispose()
    _run_alembic(env, "upgrade", "0003_transactions_categories_tags")

    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            # Old code generated holding triggers from models that still had the valuation pair.
            legacy = MetaData()
            legacy.reflect(conn, only=["holding", "holding_snapshot"])
            install_ledger_triggers(conn, legacy)
            trigger_sql = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE name = 'trg_ledger_upd_holding'"
                )
            ).scalar_one()
            assert "market_value_cents" in trigger_sql

        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="test", reason="Populate 0003"):
                _insert_rows(
                    session, "app_setting", [{"key": "currency", "value": "USD"}]
                )
                _insert_rows(
                    session,
                    "asset",
                    [
                        {"id": 1, "name": "US Dollar", "symbol": "USD"},
                        {"id": 2, "name": "VTI", "symbol": "VTI"},
                        {"id": 3, "name": "House", "symbol": None},
                    ],
                    created_at=now,
                    updated_at=now,
                )
                _insert_rows(
                    session,
                    "account",
                    [{"id": 1, "name": "Checking"}, {"id": 2, "name": "Brokerage"}],
                    created_at=now,
                    updated_at=now,
                )
                legacy_holding = {
                    "market_value_cents": None,
                    "valuation_currency": None,
                    "as_of": now,
                    "notes": None,
                }
                _insert_rows(
                    session,
                    "holding",
                    [
                        {
                            **legacy_holding,
                            "id": 1,
                            "account_id": 1,
                            "asset_id": 1,
                            "quantity": "100",
                            "market_value_cents": 10000,
                            "valuation_currency": "USD",
                            "notes": "Cash",
                        },
                        {
                            **legacy_holding,
                            "id": 2,
                            "account_id": 2,
                            "asset_id": 2,
                            "quantity": "10.5",
                            "market_value_cents": 300000,
                            "valuation_currency": "USD",
                        },
                        {
                            **legacy_holding,
                            "id": 5,
                            "account_id": 2,
                            "asset_id": 3,
                            "quantity": "0",
                            "as_of": None,
                        },
                    ],
                    created_at=now,
                    updated_at=now,
                )
                _insert_rows(
                    session,
                    "holding_snapshot",
                    [
                        (1, 1, "50", 5000, "USD", "2026-11-01T12:00:00Z", "Nov"),
                        (2, 1, "100", 10000, "USD", now, None),
                        (3, 2, "9", None, None, "2026-11-01T12:00:00Z", None),
                        (4, 2, "10.5", 300000, "USD", now, "Dec"),
                        (7, 2, "1", 1, "EUR", "2026-10-01T12:00:00Z", None),
                    ],
                    columns=(
                        "id",
                        "holding_id",
                        "quantity",
                        "market_value_cents",
                        "valuation_currency",
                        "as_of",
                        "note",
                    ),
                    created_at=now,
                )
                _insert_rows(
                    session,
                    "transaction",
                    [{"account_id": 1, "date": "2026-12-01", "amount_cents": -500}],
                    created_at=now,
                    updated_at=now,
                )
            with ledger_commit(session, actor="test", reason="Drop a snapshot"):
                session.execute(text("DELETE FROM holding_snapshot WHERE id = 3"))
            before_rows = _holding_and_snapshot_rows(session)
            commits_before = session.scalar(select(func.count(LedgerCommit.id)))
    finally:
        engine.dispose()

    def _assert_head_schema(conn: Any) -> None:
        insp = inspect(conn)
        assert [c["name"] for c in insp.get_columns("holding")] == [
            c.strip() for c in _HOLDING_COLUMNS.split(",")
        ]
        assert [c["name"] for c in insp.get_columns("holding_snapshot")] == [
            c.strip() for c in _SNAPSHOT_COLUMNS.split(",")
        ]
        assert insp.get_check_constraints("holding") == []
        assert insp.get_check_constraints("holding_snapshot") == []
        assert {
            (fk["name"], fk["referred_table"], tuple(fk["constrained_columns"]))
            for fk in insp.get_foreign_keys("holding")
        } == {
            ("fk_holding_account_id", "account", ("account_id",)),
            ("fk_holding_asset_id", "asset", ("asset_id",)),
        }
        assert [
            (fk["name"], fk["referred_table"])
            for fk in insp.get_foreign_keys("holding_snapshot")
        ] == [("fk_holding_snapshot_holding_id", "holding")]
        assert [
            (uc["name"], uc["column_names"])
            for uc in insp.get_unique_constraints("holding")
        ] == [("uq_holding_account_asset", ["account_id", "asset_id"])]
        assert {
            (i["name"], tuple(i["column_names"])) for i in insp.get_indexes("holding")
        } == {
            ("ix_holding_account_id", ("account_id",)),
            ("ix_holding_asset_id", ("asset_id",)),
        }
        assert {
            (i["name"], tuple(i["column_names"]))
            for i in insp.get_indexes("holding_snapshot")
        } == {
            ("ix_holding_snapshot_as_of", ("as_of",)),
            ("ix_holding_snapshot_holding_as_of_id", ("holding_id", "as_of", "id")),
        }
        assert {
            (i["name"], tuple(i["column_names"]))
            for i in insp.get_indexes("asset_rate")
        } == {
            (
                "ix_asset_rate_asset_quote_as_of_id",
                ("asset_id", "quote_asset_id", "as_of", "id"),
            ),
            ("ix_asset_rate_quote_asset_id", ("quote_asset_id",)),
            ("ix_asset_rate_as_of", ("as_of",)),
        }
        assert [c["name"] for c in insp.get_check_constraints("asset_rate")] == [
            "ck_asset_rate_distinct_assets"
        ]
        assert not [t for t in insp.get_table_names() if t.startswith("_rebuild_")]
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
        assert verify_ledger_triggers(conn) == []

    _run_alembic(env, "upgrade", "head")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            _assert_head_schema(conn)
        factory = build_session_factory(engine)
        with factory() as session:
            assert _holding_and_snapshot_rows(session) == before_rows
            # Schema migration writes no ledger history; legacy settings are left untouched.
            assert session.scalar(select(func.count(LedgerCommit.id))) == commits_before
            assert session.get(AppSetting, "currency") is not None

            with pytest.raises(
                IntegrityError, match="requires an active ledger_commit"
            ):
                session.execute(text("UPDATE holding SET quantity = '1'"))
            session.rollback()
            with (
                pytest.raises(IntegrityError, match="uq_holding_account_asset|UNIQUE"),
                ledger_commit(session, actor="test", reason="Duplicate holding"),
            ):
                session.execute(
                    text(
                        "INSERT INTO holding (account_id, asset_id, quantity, created_at, "
                        f"updated_at) VALUES (1, 1, '1', '{now}', '{now}')"
                    )
                )
            with ledger_commit(session, actor="test", reason="Post-0004 writes"):
                session.execute(
                    text("UPDATE holding SET quantity = '101' WHERE id = 1")
                )
                session.add(
                    AssetRate(
                        asset_id=2,
                        quote_asset_id=1,
                        rate="295",
                        as_of=now,
                        created_at=now,
                    )
                )
            assert set(_latest_patch_after(session, "holding")) == {
                c.strip() for c in _HOLDING_COLUMNS.split(",")
            }
            assert _latest_patch_after(session, "asset_rate")["rate"] == "295"
            with ledger_commit(session, actor="test", reason="Restore quantity"):
                session.execute(
                    text("UPDATE holding SET quantity = '100' WHERE id = 1")
                )
    finally:
        engine.dispose()

    _run_alembic(env, "downgrade", "0003_transactions_categories_tags")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            insp = inspect(conn)
            assert "asset_rate" not in insp.get_table_names()
            holding_cols = [c["name"] for c in insp.get_columns("holding")]
            assert holding_cols[5:7] == ["market_value_cents", "valuation_currency"]
            assert {c["name"] for c in insp.get_check_constraints("holding")} == {
                "ck_holding_valuation_pair"
            }
            assert {
                c["name"] for c in insp.get_check_constraints("holding_snapshot")
            } == {"ck_holding_snapshot_valuation_pair"}
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert verify_ledger_triggers(conn) == []
            assert (
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM holding WHERE market_value_cents IS NOT NULL"
                    )
                ).scalar_one()
                == 0
            )
        factory = build_session_factory(engine)
        with factory() as session:
            assert _holding_and_snapshot_rows(session) == before_rows
            # Downgraded triggers capture the restored valuation columns again.
            with ledger_commit(session, actor="test", reason="Legacy valuation"):
                session.execute(
                    text(
                        "UPDATE holding SET market_value_cents = 10000, "
                        "valuation_currency = 'USD' WHERE id = 1"
                    )
                )
            assert (
                _latest_patch_after(session, "holding")["market_value_cents"] == 10000
            )
            with (
                pytest.raises(
                    IntegrityError, match="ck_holding_snapshot_valuation_pair"
                ),
                ledger_commit(session, actor="test", reason="Half valuation"),
            ):
                session.execute(
                    text(
                        "INSERT INTO holding_snapshot (holding_id, quantity, "
                        "valuation_currency, as_of, created_at) VALUES "
                        f"(1, '1', 'USD', '{now}', '{now}')"
                    )
                )
    finally:
        engine.dispose()

    _run_alembic(env, "upgrade", "head")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            _assert_head_schema(conn)
        factory = build_session_factory(engine)
        with factory() as session:
            assert _holding_and_snapshot_rows(session) == before_rows
    finally:
        engine.dispose()
