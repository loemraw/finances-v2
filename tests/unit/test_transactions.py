"""Comprehensive unit tests for categories, tags, transactions, splits, transfers, bulk, history, and seed."""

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
from app.models import (
    Account,
    Asset,
    AssetRate,
    Category,
    CategoryGroup,
    Holding,
    HoldingSnapshot,
    Tag,
    Transaction,
    TransactionTag,
)
from app.money import amount_sign, amount_to_scaled_int, negate_amount
from app.services.seed import seed_database
from app.validation import (
    MAX_INT64,
    MIN_INT64,
    normalize_iso_date,
    normalize_optional_currency,
    normalize_required_currency,
    validate_int64,
)
from fastapi import FastAPI
from sqlalchemy import MetaData, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_ = models.__all__

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"

CATEGORY_OUT_KEYS = {
    "id",
    "group_id",
    "group_name",
    "name",
    "sort_order",
    "status",
    "archived_at",
    "created_at",
    "updated_at",
}


class SyncAsgiClient:
    """Synchronous wrapper around httpx.AsyncClient + ASGITransport."""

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
    engine = build_engine(f"sqlite:///{tmp_path / 'tx_unit.db'}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    factory = build_session_factory(engine)
    with factory() as session:
        yield session
    engine.dispose()


@pytest.fixture()
def api_client(tmp_path: Path) -> Iterator[SyncAsgiClient]:
    db_path = tmp_path / "tx_api_unit.db"
    app = create_app(Settings(database_url=f"sqlite:///{db_path}"))
    with SyncAsgiClient(app) as client:
        yield client


def _commit_count(client: SyncAsgiClient) -> int:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    return int(resp.json()["commit_count"])


def _create_asset(
    client: SyncAsgiClient,
    name: str = "US Dollar",
    symbol: str | None = "USD",
) -> dict[str, Any]:
    resp = client.post("/api/assets", json={"name": name, "symbol": symbol})
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _set_base_asset(client: SyncAsgiClient, asset_id: int) -> None:
    resp = client.put("/api/settings/base_asset_id", json={"value": str(asset_id)})
    assert resp.status_code == 200, resp.text


def _setup_base_usd(client: SyncAsgiClient) -> dict[str, Any]:
    usd = _create_asset(client, "US Dollar", "USD")
    _set_base_asset(client, usd["id"])
    return usd


def _totals_map(body: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {entry["asset_id"]: entry for entry in body["totals_by_asset"]}


def _extra_forbidden_fields(resp: httpx.Response) -> list[str]:
    """Body fields a 422 response rejected as unknown (Pydantic extra="forbid")."""
    return [
        str(err["loc"][-1])
        for err in resp.json()["detail"]
        if err["type"] == "extra_forbidden"
    ]


def _create_account(client: SyncAsgiClient, name: str = "Checking") -> dict[str, Any]:
    resp = client.post("/api/accounts", json={"name": name})
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _create_group(
    client: SyncAsgiClient,
    name: str = "Essentials",
    sort_order: int = 0,
) -> dict[str, Any]:
    resp = client.post(
        "/api/category-groups",
        json={"name": name, "sort_order": sort_order},
    )
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _create_category(
    client: SyncAsgiClient,
    group_id: int,
    name: str = "Groceries",
    *,
    sort_order: int = 0,
) -> dict[str, Any]:
    resp = client.post(
        "/api/categories",
        json={"group_id": group_id, "name": name, "sort_order": sort_order},
    )
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _create_tag(client: SyncAsgiClient, name: str = "recurring") -> dict[str, Any]:
    resp = client.post("/api/tags", json={"name": name})
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _create_tx(client: SyncAsgiClient, **kwargs: Any) -> dict[str, Any]:
    resp = client.post("/api/transactions", json=kwargs)
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def test_validation_helpers_date_int64_currency() -> None:
    assert normalize_iso_date("2026-12-16") == "2026-12-16"
    assert normalize_iso_date("2024-02-29") == "2024-02-29"
    for bad_date in (
        "",
        "   ",
        " 2026-12-16",
        "2026-12-16 ",
        "2026-2-6",
        "2026-02-30",
        "2025-02-29",
        "2026-12-16T00:00:00Z",
        20261216,
        None,
    ):
        with pytest.raises(ValueError):
            normalize_iso_date(bad_date)

    assert validate_int64(0) == 0
    assert validate_int64(MIN_INT64) == MIN_INT64
    assert validate_int64(MAX_INT64) == MAX_INT64
    for bad_int in (True, False, 1.5, "10", MIN_INT64 - 1, MAX_INT64 + 1, None):
        with pytest.raises(ValueError):
            validate_int64(bad_int)

    assert normalize_required_currency(" eur ") == "EUR"
    assert normalize_optional_currency(None, field="counterpart_currency") is None
    assert normalize_optional_currency(" gbp ", field="counterpart_currency") == "GBP"
    for bad_ccy in ("", "   ", "US", "EURO", "12A", 123, None):
        with pytest.raises(ValueError):
            normalize_required_currency(bad_ccy)


# ---------------------------------------------------------------------------
# Model constraints, strict ledger triggers, and Alembic 0003 migration
# ---------------------------------------------------------------------------


def test_strict_ledger_triggers_and_db_constraints_for_all_new_tables(
    db_session: Session,
) -> None:
    now = "2026-12-16T12:00:00Z"

    # Untracked direct writes must be rejected by BEFORE INSERT triggers.
    for stmt in (
        (
            "INSERT INTO category_group (name, created_at, updated_at) "
            f"VALUES ('Untracked', '{now}', '{now}')"
        ),
        f"INSERT INTO tag (name, created_at, updated_at) VALUES ('untracked', '{now}', '{now}')",
    ):
        with pytest.raises(IntegrityError):
            db_session.execute(text(stmt))
        db_session.rollback()

    # Valid tracked inserts across all 5 tables.
    with ledger_commit(db_session, actor="test", reason="Create baseline rows"):
        usd = Asset(name="US Dollar", symbol="USD", created_at=now, updated_at=now)
        acct = Account(name="Checking", created_at=now, updated_at=now)
        grp = CategoryGroup(name="Living", created_at=now, updated_at=now)
        tag = Tag(name="Bills", created_at=now, updated_at=now)
        db_session.add_all([usd, acct, grp, tag])
        db_session.flush()

        cat = Category(group_id=grp.id, name="Rent", created_at=now, updated_at=now)
        db_session.add(cat)
        db_session.flush()

        tx = Transaction(
            account_id=acct.id,
            date="2026-12-01",
            asset_id=usd.id,
            amount="-1500",
            category_id=cat.id,
            created_at=now,
            updated_at=now,
        )
        db_session.add(tx)
        db_session.flush()

        db_session.add(TransactionTag(transaction_id=tx.id, tag_id=tag.id))

    # Untracked update/delete on transaction and transaction_tag rejected.
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(f"UPDATE \"transaction\" SET payee = 'x' WHERE id = {tx.id}")
        )
    db_session.rollback()
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(f"DELETE FROM transaction_tag WHERE transaction_id = {tx.id}")
        )
    db_session.rollback()

    # Composite PK row_pk format in ledger_patch for transaction_tag.
    tag_patch = db_session.scalars(
        select(LedgerPatch).where(LedgerPatch.table_name == "transaction_tag")
    ).one()
    assert tag_patch.row_pk == f"{tx.id}:{tag.id}"

    # Case-insensitive uniqueness at DB level.
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Dup group"),
    ):
        db_session.add(CategoryGroup(name="living", created_at=now, updated_at=now))
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Dup cat"),
    ):
        db_session.add(
            Category(group_id=grp.id, name="RENT", created_at=now, updated_at=now)
        )
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Dup tag"),
    ):
        db_session.add(Tag(name="BILLS", created_at=now, updated_at=now))

    # DB CheckConstraints on transaction.
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="Transfer with category"),
    ):
        db_session.add(
            Transaction(
                account_id=acct.id,
                date="2026-12-02",
                asset_id=usd.id,
                amount="-1",
                category_id=cat.id,
                is_transfer=True,
                created_at=now,
                updated_at=now,
            )
        )
    with (
        pytest.raises(IntegrityError),
        ledger_commit(db_session, actor="test", reason="deleted_with_parent invalid"),
    ):
        db_session.add(
            Transaction(
                account_id=acct.id,
                date="2026-12-02",
                asset_id=usd.id,
                amount="-1",
                deleted_with_parent=True,
                created_at=now,
                updated_at=now,
            )
        )


def test_alembic_0003_upgrade_downgrade_reupgrade_preserves_triggers(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "alembic_0003.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"

    def _run_alembic(*args: str) -> None:
        subprocess.run(
            ["uv", "run", "--project", str(BACKEND_DIR), "alembic", *args],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )

    _run_alembic("upgrade", "head")
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert {
                "category_group",
                "category",
                "tag",
                "transaction",
                "transaction_tag",
            }.issubset(tables)
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()

    _run_alembic("downgrade", "0002_accounts_and_holdings")
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "transaction" not in tables
            assert "category_group" not in tables
            assert "account" in tables
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()

    _run_alembic("upgrade", "head")
    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Category Groups, Categories, and Tags
# ---------------------------------------------------------------------------


def test_category_groups_categories_tags_crud_ordering_archiving_and_noops(
    api_client: SyncAsgiClient,
) -> None:
    g_b = _create_group(api_client, name="Beta", sort_order=10)
    g_a = _create_group(api_client, name="alpha", sort_order=10)
    g_first = _create_group(api_client, name="Zebra", sort_order=1)

    # Duplicate case-insensitive name -> 409, zero commits.
    commits_before = _commit_count(api_client)
    assert (
        api_client.post("/api/category-groups", json={"name": "ALPHA"}).status_code
        == 409
    )
    assert _commit_count(api_client) == commits_before

    # Self-casing rename succeeds; exact no-op creates 0 commits.
    renamed = api_client.patch(
        f"/api/category-groups/{g_a['id']}", json={"name": "Alpha"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Alpha"
    commits_after_rename = _commit_count(api_client)
    noop = api_client.patch(f"/api/category-groups/{g_a['id']}", json={"name": "Alpha"})
    assert noop.status_code == 200
    assert _commit_count(api_client) == commits_after_rename
    assert noop.json()["updated_at"] == renamed.json()["updated_at"]

    # Explicit null on non-nullable fields -> 422.
    for bad_field in (
        {"name": None},
        {"sort_order": None},
        {"status": None},
    ):
        assert (
            api_client.patch(
                f"/api/category-groups/{g_a['id']}", json=bad_field
            ).status_code
            == 422
        )

    # kind is not a group field: POST and PATCH reject it and write nothing.
    commits_before = _commit_count(api_client)
    for kind_resp in (
        api_client.post(
            "/api/category-groups", json={"name": "Typed", "kind": "expense"}
        ),
        api_client.patch(
            f"/api/category-groups/{g_a['id']}", json={"name": "Typed", "kind": None}
        ),
    ):
        assert kind_resp.status_code == 422
        assert _extra_forbidden_fields(kind_resp) == ["kind"]
    assert _commit_count(api_client) == commits_before
    assert "kind" not in api_client.get("/api/category-groups").json()[0]

    # Create categories across groups (same name allowed across different groups).
    c1 = _create_category(api_client, g_first["id"], name="b-cat", sort_order=5)
    c2 = _create_category(api_client, g_first["id"], name="A-cat", sort_order=5)
    c3 = _create_category(api_client, g_b["id"], name="A-cat", sort_order=0)
    assert set(c1) == CATEGORY_OUT_KEYS
    assert (
        api_client.post(
            "/api/categories", json={"group_id": g_first["id"], "name": "a-CAT"}
        ).status_code
        == 409
    )

    # exclude_from_totals is not a category field: POST and PATCH reject it (even alongside
    # valid fields) and write nothing.
    commits_before = _commit_count(api_client)
    cats_before = api_client.get("/api/categories?include_archived=true").json()
    for flag in (True, False, None):
        create_resp = api_client.post(
            "/api/categories",
            json={
                "group_id": g_first["id"],
                "name": "Flagged",
                "exclude_from_totals": flag,
            },
        )
        assert create_resp.status_code == 422
        assert _extra_forbidden_fields(create_resp) == ["exclude_from_totals"]
        for flag_patch in (
            {"exclude_from_totals": flag},
            {"name": "Renamed", "exclude_from_totals": flag},
        ):
            patch_resp = api_client.patch(
                f"/api/categories/{c1['id']}", json=flag_patch
            )
            assert patch_resp.status_code == 422
            assert _extra_forbidden_fields(patch_resp) == ["exclude_from_totals"]
    assert api_client.get("/api/categories?include_archived=true").json() == cats_before
    assert _commit_count(api_client) == commits_before
    assert (
        api_client.post(
            "/api/categories", json={"group_id": 99999, "name": "X"}
        ).status_code
        == 404
    )

    # Ordering: sort_order ASC, LOWER(name) ASC, id ASC.
    groups = api_client.get("/api/category-groups").json()
    assert [g["id"] for g in groups] == [g_first["id"], g_a["id"], g_b["id"]]
    assert [c["id"] for c in groups[0]["categories"]] == [c2["id"], c1["id"]]

    # A group with an active category can't be archived -> 409, zero commits.
    commits_before = _commit_count(api_client)
    assert (
        api_client.patch(
            f"/api/category-groups/{g_b['id']}", json={"status": "archived"}
        ).status_code
        == 409
    )
    assert _commit_count(api_client) == commits_before

    # Archive c1, c3 and then g_b; verify include_archived filtering.
    for path in (
        f"/api/categories/{c1['id']}",
        f"/api/categories/{c3['id']}",
        f"/api/category-groups/{g_b['id']}",
    ):
        assert api_client.patch(path, json={"status": "archived"}).status_code == 200

    # Archiving an archived group again creates 0 commits.
    commits_before = _commit_count(api_client)
    assert (
        api_client.patch(
            f"/api/category-groups/{g_b['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert _commit_count(api_client) == commits_before

    active_groups = api_client.get("/api/category-groups").json()
    assert [g["id"] for g in active_groups] == [g_first["id"], g_a["id"]]
    assert [c["id"] for c in active_groups[0]["categories"]] == [c2["id"]]

    all_groups = api_client.get("/api/category-groups?include_archived=true").json()
    assert len(all_groups) == 3
    assert [c["id"] for c in all_groups[0]["categories"]] == [c2["id"], c1["id"]]

    # GET single group includes ALL its categories regardless of archive status.
    single_g = api_client.get(f"/api/category-groups/{g_first['id']}").json()
    assert [c["id"] for c in single_g["categories"]] == [c2["id"], c1["id"]]

    # GET /api/categories omits archived categories.
    active_cats = api_client.get("/api/categories").json()
    assert [c["id"] for c in active_cats] == [c2["id"]]
    all_cats = api_client.get("/api/categories?include_archived=true").json()
    assert [c["id"] for c in all_cats] == [c2["id"], c1["id"], c3["id"]]
    assert api_client.get("/api/categories?group_id=99999").json() == []

    # Creating or moving into archived group -> 409; activating category in archived group -> 409.
    assert (
        api_client.post(
            "/api/categories", json={"group_id": g_b["id"], "name": "New"}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/categories/{c2['id']}", json={"group_id": g_b["id"]}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/categories/{c3['id']}", json={"status": "active"}
        ).status_code
        == 409
    )
    # Moving archived c3 into active g_a AND activating in one PATCH succeeds!
    moved = api_client.patch(
        f"/api/categories/{c3['id']}", json={"group_id": g_a["id"], "status": "active"}
    )
    assert moved.status_code == 200
    assert moved.json()["group_id"] == g_a["id"]
    assert moved.json()["status"] == "active"

    # Tags CRUD, ordering, self-casing rename, archiving, no-op.
    t2 = _create_tag(api_client, "beta")
    t1 = _create_tag(api_client, "Alpha")
    assert api_client.post("/api/tags", json={"name": "ALPHA"}).status_code == 409
    assert [t["id"] for t in api_client.get("/api/tags").json()] == [t1["id"], t2["id"]]
    assert (
        api_client.patch(f"/api/tags/{t2['id']}", json={"name": "Beta"}).status_code
        == 200
    )
    c_before = _commit_count(api_client)
    assert (
        api_client.patch(f"/api/tags/{t2['id']}", json={"name": "Beta"}).status_code
        == 200
    )
    assert _commit_count(api_client) == c_before
    assert (
        api_client.patch(
            f"/api/tags/{t2['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert [t["id"] for t in api_client.get("/api/tags").json()] == [t1["id"]]
    assert [
        t["id"] for t in api_client.get("/api/tags?include_archived=true").json()
    ] == [
        t1["id"],
        t2["id"],
    ]


# ---------------------------------------------------------------------------
# Transactions CRUD, Paired Transfers, Validation, Holdings Decoupling
# ---------------------------------------------------------------------------


def test_transactions_crud_transfers_patch_and_decoupling(
    api_client: SyncAsgiClient, tmp_path: Path
) -> None:
    # Create assets + account with initial holding to verify transactions never touch holdings.
    usd = _setup_base_usd(api_client)
    eur = _create_asset(api_client, "Euro", "EUR")
    gbp = _create_asset(api_client, "British Pound", "GBP")
    acct1 = api_client.post(
        "/api/accounts",
        json={
            "name": "Checking",
            "initial_holdings": [
                {
                    "asset_id": usd["id"],
                    "quantity": "1000",
                }
            ],
        },
    ).json()
    acct2 = _create_account(api_client, "Card")
    acct3 = _create_account(api_client, "Savings")
    grp = _create_group(api_client, "Living")
    cat = _create_category(api_client, grp["id"], "Food")
    tag1 = _create_tag(api_client, "dining")
    tag2 = _create_tag(api_client, "work")

    # Strict validation checks (422) — zero commits on failure.
    commits_before = _commit_count(api_client)
    for bad_payload in (
        {"account_id": acct1["id"], "date": "2026-02-30", "amount": "-1"},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": True},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": 12.5},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": -100},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": "NaN"},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": "1e-19"},
        {"account_id": acct1["id"], "date": "2026-12-01", "amount": "1" + "0" * 38},
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "extra": 1,
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount_cents": -100,
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "currency": "USD",
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "is_transfer": True,
            "category_id": cat["id"],
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "transfer_account_id": acct2["id"],
            "is_transfer": False,
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "counterpart_amount": "1",
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "counterpart_asset_id": eur["id"],
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "transfer_account_id": acct1["id"],
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "0",
            "transfer_account_id": acct2["id"],
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "transfer_account_id": acct2["id"],
            "counterpart_asset_id": eur["id"],
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "transfer_account_id": acct2["id"],
            "counterpart_amount": "0.99",
        },
        {
            "account_id": acct1["id"],
            "date": "2026-12-01",
            "amount": "-1",
            "tag_ids": [tag1["id"], tag1["id"]],
        },
    ):
        assert (
            api_client.post("/api/transactions", json=bad_payload).status_code == 422
        ), bad_payload
    assert _commit_count(api_client) == commits_before

    # Create regular transaction; verify holdings untouched and blank payee/note normalized to None.
    tx = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-10",
        asset_id=usd["id"],
        amount="-25.00",
        payee="   ",
        note="Lunch",
        category_id=cat["id"],
        tag_ids=[tag2["id"], tag1["id"]],
    )
    assert tx["asset_id"] == usd["id"]
    assert tx["asset"] == usd
    assert tx["amount"] == "-25"
    assert "currency" not in tx
    assert "amount_cents" not in tx
    assert tx["payee"] is None
    assert tx["note"] == "Lunch"
    assert [t["name"] for t in tx["tags"]] == ["dining", "work"]
    assert "deleted_with_parent" not in tx

    acct1_after = api_client.get(f"/api/accounts/{acct1['id']}").json()
    assert acct1_after["holdings"][0]["quantity"] == "1000"

    # Archive category & tag; retaining already-assigned archived cat/tag on PATCH succeeds!
    assert (
        api_client.patch(
            f"/api/categories/{cat['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        api_client.patch(
            f"/api/tags/{tag1['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    patched_keep = api_client.patch(
        f"/api/transactions/{tx['id']}",
        json={
            "payee": "Cafe",
            "category_id": cat["id"],
            "tag_ids": [tag1["id"], tag2["id"]],
        },
    )
    assert patched_keep.status_code == 200
    assert patched_keep.json()["payee"] == "Cafe"

    # Setting is_transfer=true clears category_id atomically.
    to_tr = api_client.patch(
        f"/api/transactions/{tx['id']}", json={"is_transfer": True}
    )
    assert to_tr.status_code == 200
    assert to_tr.json()["is_transfer"] is True
    assert to_tr.json()["category_id"] is None

    # No-op PATCH (including equivalent decimal spelling) creates 0 commits.
    c_before = _commit_count(api_client)
    noop = api_client.patch(
        f"/api/transactions/{tx['id']}", json={"payee": "Cafe", "amount": "-25.000"}
    )
    assert noop.status_code == 200
    assert _commit_count(api_client) == c_before

    # Create paired cross-asset transfer in ONE commit (tags apply to primary only).
    c_before = _commit_count(api_client)
    paired = _create_tx(
        api_client,
        account_id=acct1["id"],
        transfer_account_id=acct2["id"],
        date="2026-12-11",
        asset_id=usd["id"],
        amount="-100.00",
        counterpart_asset_id=eur["id"],
        counterpart_amount="92.00",
        payee="Wire",
        note="FX transfer",
        reviewed=True,
        tag_ids=[tag2["id"]],
    )
    assert _commit_count(api_client) == c_before + 1
    assert paired["is_transfer"] is True
    assert paired["transfer_counterpart"] is not None
    assert paired["transfer_counterpart"]["asset_id"] == eur["id"]
    assert paired["transfer_counterpart"]["asset"] == eur
    assert paired["transfer_counterpart"]["amount"] == "92"
    cp_id = paired["transfer_counterpart"]["transaction_id"]
    cp_tx = api_client.get(f"/api/transactions/{cp_id}").json()
    assert cp_tx["account_id"] == acct2["id"]
    assert cp_tx["amount"] == "92"
    assert cp_tx["asset_id"] == eur["id"]
    assert cp_tx["asset"] == eur
    assert cp_tx["payee"] == "Wire"
    assert cp_tx["tags"] == []
    assert [t["id"] for t in paired["tags"]] == [tag2["id"]]

    # Paired transfer PATCH restrictions: is_transfer=false, amount, asset_id, counterpart account -> 409.
    assert (
        api_client.patch(
            f"/api/transactions/{paired['id']}", json={"is_transfer": False}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/transactions/{paired['id']}", json={"amount": "-99.99"}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/transactions/{paired['id']}", json={"asset_id": gbp["id"]}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/transactions/{paired['id']}", json={"account_id": acct2["id"]}
        ).status_code
        == 409
    )
    # Moving paired transfer to a 3rd active account IS allowed!
    moved = api_client.patch(
        f"/api/transactions/{paired['id']}", json={"account_id": acct3["id"]}
    )
    assert moved.status_code == 200
    assert moved.json()["account_id"] == acct3["id"]


# ---------------------------------------------------------------------------
# Splits, Re-splits, Same-Second Delete/Restore, Unsplit, and Transfer Child
# ---------------------------------------------------------------------------


def test_splits_resplits_same_second_delete_restore_and_unsplit(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    eur = _create_asset(api_client, "Euro", "EUR")
    acct1 = _create_account(api_client, "Checking")
    acct2 = _create_account(api_client, "Card")
    acct3 = _create_account(api_client, "Savings")
    grp = _create_group(api_client, "General")
    c_food = _create_category(api_client, grp["id"], "Food")
    c_home = _create_category(api_client, grp["id"], "Home")
    t1 = _create_tag(api_client, "shared")
    t2 = _create_tag(api_client, "urgent")

    parent = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-10",
        amount="-100",
        payee="Superstore",
        note="Parent note",
        category_id=c_food["id"],
        reviewed=True,
        tag_ids=[t1["id"]],
    )

    # Bad split sum / single line / zero line / explicit reviewed: null -> 422.
    for bad_splits in (
        [{"amount": "-100"}],
        [{"amount": "-60"}, {"amount": "-30"}],
        [{"amount": "-100"}, {"amount": "0"}],
        [{"amount": "-100"}, {"amount": "-0.00"}],
        [{"amount": "-50", "reviewed": None}, {"amount": "-50"}],
        [{"amount_cents": -5000}, {"amount_cents": -5000}],
    ):
        assert (
            api_client.put(
                f"/api/transactions/{parent['id']}/splits", json={"splits": bad_splits}
            ).status_code
            == 422
        )

    # Split parent (one inherits payee/reviewed, one clears payee via null and sets reviewed=False).
    c_before = _commit_count(api_client)
    split_resp = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "amount": "-60.00",
                    "category_id": c_food["id"],
                    "tag_ids": [t1["id"]],
                },
                {
                    "amount": "-40",
                    "category_id": c_home["id"],
                    "payee": None,
                    "note": "Soap",
                    "reviewed": False,
                },
            ],
            "reason": "Initial split",
        },
    )
    assert split_resp.status_code == 200
    assert _commit_count(api_client) == c_before + 1
    sp = split_resp.json()
    assert sp["is_split_parent"] is True
    assert sp["category_id"] is None
    assert sp["tags"] == []
    assert len(sp["splits"]) == 2
    child1, child2 = sp["splits"]
    assert "splits" not in child1
    assert child1["asset_id"] == usd["id"]
    assert child1["amount"] == "-60"
    assert child1["payee"] == "Superstore"
    assert child1["reviewed"] is True
    assert child2["asset_id"] == usd["id"]
    assert child2["amount"] == "-40"
    assert child2["payee"] is None
    assert child2["reviewed"] is False

    # Changing asset_id on split parent with no paired children propagates atomically to active children.
    c_before = _commit_count(api_client)
    ch_asset = api_client.patch(
        f"/api/transactions/{parent['id']}",
        json={"asset_id": eur["id"], "reason": "Move split to EUR"},
    )
    assert ch_asset.status_code == 200
    assert _commit_count(api_client) == c_before + 1
    assert ch_asset.json()["asset_id"] == eur["id"]
    assert [c["asset_id"] for c in ch_asset.json()["splits"]] == [eur["id"], eur["id"]]
    # History records parent + both active children asset_id changes in that single commit.
    split_asset_entry = api_client.get(
        f"/api/transactions/{parent['id']}/history?limit=1"
    ).json()[0]
    assert split_asset_entry["reason"] == "Move split to EUR"
    assert {c["target_transaction_id"] for c in split_asset_entry["changes"]} == {
        parent["id"],
        child1["id"],
        child2["id"],
    }
    for change in split_asset_entry["changes"]:
        assert change["fields"]["asset_id"] == {
            "old": usd["id"],
            "new": eur["id"],
            "old_label": "US Dollar",
            "new_label": "Euro",
        }
    # Switch back to USD for subsequent transfer link.
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"asset_id": usd["id"]}
        ).status_code
        == 200
    )

    # Parent PATCH rejects category_id, is_transfer=true, any tag_ids (even []), amount change.
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"category_id": c_food["id"]}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"is_transfer": True}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"tag_ids": []}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"amount": "-90"}
        ).status_code
        == 422
    )

    # Child PATCH rejects account_id, asset_id, date, amount, status changes.
    for bad_child_patch in (
        {"account_id": acct2["id"]},
        {"asset_id": eur["id"]},
        {"date": "2026-12-11"},
        {"amount": "-50"},
        {"status": "reconciled"},
    ):
        assert (
            api_client.patch(
                f"/api/transactions/{child1['id']}", json=bad_child_patch
            ).status_code
            == 422
        )

    # Re-split: keep child1, replace child2 with child3 (transfer line!).
    resplit = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "id": child1["id"],
                    "amount": "-70",
                    "category_id": c_food["id"],
                    "tag_ids": [t1["id"]],
                },
                {"amount": "-30", "is_transfer": True, "payee": "Card Split"},
            ],
            "reason": "Re-split",
        },
    )
    assert resplit.status_code == 200
    new_splits = resplit.json()["splits"]
    assert len(new_splits) == 2
    assert new_splits[0]["id"] == child1["id"]
    assert new_splits[0]["payee"] == "Superstore"  # preserved when omitted
    assert new_splits[0]["reviewed"] is True  # preserved when omitted
    child3 = new_splits[1]
    assert child3["id"] != child2["id"]
    assert child3["asset_id"] == usd["id"]
    # Superseded child2 is now soft-deleted.
    assert (
        api_client.get(f"/api/transactions/{child2['id']}").json()["deleted_at"]
        is not None
    )

    # Link child3 as a paired transfer with a tx in acct2!
    cp_tx = _create_tx(
        api_client, account_id=acct2["id"], date="2026-12-10", amount="30"
    )
    linked = api_client.post(
        f"/api/transactions/{child3['id']}/transfer-link",
        json={"counterpart_transaction_id": cp_tx["id"]},
    )
    assert linked.status_code == 200

    # Parent propagation blocked if asset_id changes or moving to child3's counterpart account (acct2).
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"asset_id": eur["id"]}
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/transactions/{parent['id']}", json={"account_id": acct2["id"]}
        ).status_code
        == 409
    )
    # Moving parent to 3rd account + updating date/status propagates atomically to child1 and child3!
    prop = api_client.patch(
        f"/api/transactions/{parent['id']}",
        json={"account_id": acct3["id"], "date": "2026-12-12", "status": "reconciled"},
    )
    assert prop.status_code == 200
    for ch in prop.json()["splits"]:
        assert ch["account_id"] == acct3["id"]
        assert ch["date"] == "2026-12-12"
        assert ch["status"] == "reconciled"

    # Same-second delete + restore of parent MUST unlink child3's transfer and restore ONLY child1 + child3
    # (NEVER superseded child2!).
    assert api_client.delete(f"/api/transactions/{parent['id']}").status_code == 204
    # Counterpart is now unlinked, keeps is_transfer=True.
    cp_after_del = api_client.get(f"/api/transactions/{cp_tx['id']}").json()
    assert cp_after_del["is_transfer"] is True
    assert cp_after_del["transfer_transaction_id"] is None
    # Soft-deleted parent GET lists ONLY deleted_with_parent children (child1 and child3, NOT child2).
    del_parent = api_client.get(f"/api/transactions/{parent['id']}").json()
    assert del_parent["deleted_at"] is not None
    assert [c["id"] for c in del_parent["splits"]] == [child1["id"], child3["id"]]

    # Idempotent delete is 204 no-op (0 commits).
    c_before = _commit_count(api_client)
    assert api_client.delete(f"/api/transactions/{parent['id']}").status_code == 204
    assert _commit_count(api_client) == c_before

    # Direct delete/restore on split child -> 409.
    assert api_client.delete(f"/api/transactions/{child1['id']}").status_code == 409
    assert (
        api_client.post(f"/api/transactions/{child1['id']}/restore").status_code == 409
    )

    # Restore parent with NO body -> restores ONLY child1 and child3; child2 remains soft-deleted!
    restored = api_client.post(f"/api/transactions/{parent['id']}/restore")
    assert restored.status_code == 200
    assert restored.json()["deleted_at"] is None
    assert [c["id"] for c in restored.json()["splits"]] == [child1["id"], child3["id"]]
    assert (
        api_client.get(f"/api/transactions/{child2['id']}").json()["deleted_at"]
        is not None
    )

    # Idempotent restore with {} is 200 no-op (0 commits).
    c_before = _commit_count(api_client)
    assert (
        api_client.post(
            f"/api/transactions/{parent['id']}/restore", json={}
        ).status_code
        == 200
    )
    assert _commit_count(api_client) == c_before

    # Unsplit parent keeping existing note (note omitted), setting category and tag!
    unsplit = api_client.post(
        f"/api/transactions/{parent['id']}/unsplit",
        json={"category_id": c_food["id"], "tag_ids": [t2["id"]]},
    )
    assert unsplit.status_code == 200
    u = unsplit.json()
    assert u["is_split_parent"] is False
    assert u["splits"] == []
    assert u["category_id"] == c_food["id"]
    assert u["note"] == "Parent note"
    assert [t["id"] for t in u["tags"]] == [t2["id"]]


# ---------------------------------------------------------------------------
# Tag Endpoints & Transfer Link/Unlink Idempotency
# ---------------------------------------------------------------------------


def test_tag_endpoints_and_transfer_link_unlink(api_client: SyncAsgiClient) -> None:
    _setup_base_usd(api_client)
    acct1 = _create_account(api_client, "A1")
    acct2 = _create_account(api_client, "A2")
    t1 = _create_tag(api_client, "alpha")
    t2 = _create_tag(api_client, "beta")
    tx1 = _create_tx(
        api_client, account_id=acct1["id"], date="2026-12-01", amount="-50"
    )
    tx2 = _create_tx(api_client, account_id=acct2["id"], date="2026-12-01", amount="50")

    # Add tags & idempotent re-add (0 commits).
    r = api_client.post(
        f"/api/transactions/{tx1['id']}/tags", json={"tag_ids": [t1["id"], t2["id"]]}
    )
    assert r.status_code == 200
    c_before = _commit_count(api_client)
    assert (
        api_client.post(
            f"/api/transactions/{tx1['id']}/tags", json={"tag_ids": [t1["id"]]}
        ).status_code
        == 200
    )
    assert _commit_count(api_client) == c_before

    # Remove tag & idempotent re-remove (0 commits); blank reason -> 422; unknown tag -> 404.
    assert (
        api_client.delete(
            f"/api/transactions/{tx1['id']}/tags/{t1['id']}?reason=+++"
        ).status_code
        == 422
    )
    assert (
        api_client.delete(f"/api/transactions/{tx1['id']}/tags/99999").status_code
        == 404
    )
    assert (
        api_client.delete(f"/api/transactions/{tx1['id']}/tags/{t1['id']}").status_code
        == 200
    )
    c_before = _commit_count(api_client)
    assert (
        api_client.delete(f"/api/transactions/{tx1['id']}/tags/{t1['id']}").status_code
        == 200
    )
    assert _commit_count(api_client) == c_before

    # Transfer link & idempotent re-link & unlink & idempotent re-unlink.
    assert (
        api_client.post(
            f"/api/transactions/{tx1['id']}/transfer-link",
            json={"counterpart_transaction_id": tx1["id"]},
        ).status_code
        == 422
    )
    linked = api_client.post(
        f"/api/transactions/{tx1['id']}/transfer-link",
        json={"counterpart_transaction_id": tx2["id"]},
    )
    assert linked.status_code == 200
    assert linked.json()["transfer_transaction_id"] == tx2["id"]
    c_before = _commit_count(api_client)
    assert (
        api_client.post(
            f"/api/transactions/{tx1['id']}/transfer-link",
            json={"counterpart_transaction_id": tx2["id"]},
        ).status_code
        == 200
    )
    assert _commit_count(api_client) == c_before

    assert (
        api_client.delete(
            f"/api/transactions/{tx1['id']}/transfer-link?reason=++"
        ).status_code
        == 422
    )
    unlinked = api_client.delete(f"/api/transactions/{tx1['id']}/transfer-link")
    assert unlinked.status_code == 200
    assert unlinked.json()["is_transfer"] is True
    assert unlinked.json()["transfer_transaction_id"] is None
    c_before = _commit_count(api_client)
    assert (
        api_client.delete(f"/api/transactions/{tx1['id']}/transfer-link").status_code
        == 200
    )
    assert _commit_count(api_client) == c_before


# ---------------------------------------------------------------------------
# Listing, Filtering, Sorting, Pagination & Totals (leaf & top_level)
# ---------------------------------------------------------------------------


def test_list_transactions_leaf_and_top_level_filters_and_totals(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    eur = _create_asset(api_client, "Euro", "EUR")
    acct1 = _create_account(api_client, "Checking")
    acct2 = _create_account(api_client, "Card")
    g_inc = _create_group(api_client, "Income")
    g_exp = _create_group(api_client, "Expenses")
    c_sal = _create_category(api_client, g_inc["id"], "Salary")
    c_food = _create_category(api_client, g_exp["id"], "Food")
    c_reimb = _create_category(api_client, g_exp["id"], "Reimbursable")
    t_a = _create_tag(api_client, "tag-a")
    t_b = _create_tag(api_client, "tag-b")

    # 1. Income (+500 USD)
    _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-01",
        amount="500",
        payee="Employer 100%",
        category_id=c_sal["id"],
        tag_ids=[t_a["id"], t_b["id"]],
        reviewed=True,
        status="reconciled",
    )
    # 2. Uncategorized outflow (-20 USD)
    _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-02",
        amount="-20",
        payee="Mystery Shop",
        status="pending",
    )
    # 3. Reimbursable outflow (-30 USD)
    _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-03",
        amount="-30",
        payee="Work Flight",
        category_id=c_reimb["id"],
        tag_ids=[t_a["id"]],
    )
    # 4. Split parent (-100 USD) -> -60 Food + -40 Reimbursable
    split_parent = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-04",
        amount="-100",
        payee="Target",
    )
    api_client.put(
        f"/api/transactions/{split_parent['id']}/splits",
        json={
            "splits": [
                {
                    "amount": "-60",
                    "category_id": c_food["id"],
                    "note": "groceries_special",
                },
                {
                    "amount": "-40",
                    "category_id": c_reimb["id"],
                    "note": "office supplies",
                },
            ]
        },
    )
    # 5. Split parent (-50 USD) -> -30 Reimbursable + -20 unlinked transfer
    transfer_split_parent = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-05",
        amount="-50",
        payee="Part Transfer",
    )
    api_client.put(
        f"/api/transactions/{transfer_split_parent['id']}/splits",
        json={
            "splits": [
                {"amount": "-30", "category_id": c_reimb["id"]},
                {"amount": "-20", "is_transfer": True},
            ]
        },
    )
    # 6. Paired transfer (-80 Checking <-> +80 Card)
    _create_tx(
        api_client,
        account_id=acct1["id"],
        transfer_account_id=acct2["id"],
        date="2026-12-06",
        amount="-80",
        payee="Card Pay",
    )
    # 7. EUR expense (-15 EUR)
    _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-07",
        asset_id=eur["id"],
        amount="-15",
        payee="Bistro",
        category_id=c_food["id"],
    )

    # Validation errors on conflicting / malformed query params.
    assert (
        api_client.get(
            f"/api/transactions?uncategorized=true&category_id={c_food['id']}"
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            "/api/transactions?start_date=2026-12-10&end_date=2026-12-01"
        ).status_code
        == 422
    )
    assert (
        api_client.get("/api/transactions?min_amount=10&max_amount=9").status_code
        == 422
    )
    assert api_client.get("/api/transactions?min_amount=not-a-num").status_code == 422
    assert api_client.get("/api/transactions?max_amount=NaN").status_code == 422
    assert api_client.get("/api/transactions?asset_id=abc").status_code == 422
    assert api_client.get("/api/transactions?start_date=bad-date").status_code == 422

    # Unknown and out-of-int64 asset_id return empty list with totals_by_asset == [].
    for unknown_aid in (99999, MAX_INT64 + 1, MIN_INT64 - 1):
        empty_resp = api_client.get(f"/api/transactions?asset_id={unknown_aid}")
        assert empty_resp.status_code == 200
        assert empty_resp.json()["items"] == []
        assert empty_resp.json()["total_count"] == 0
        assert empty_resp.json()["totals_by_asset"] == []

    # Leaf view default (all transfer statuses), paginated limit=2: totals cover ALL matched leaves!
    leaf_all = api_client.get("/api/transactions?limit=2&offset=0").json()
    assert len(leaf_all["items"]) == 2
    assert leaf_all["total_count"] == 10  # 1+1+1+2+2+2+1 (no split parents)
    assert "totals_by_currency" not in leaf_all
    # totals_by_asset ordered like GET /api/assets: Euro before US Dollar.
    assert [t["asset_id"] for t in leaf_all["totals_by_asset"]] == [
        eur["id"],
        usd["id"],
    ]
    by_asset = _totals_map(leaf_all)
    # Every non-transfer USD leaf counts, Reimbursable included:
    # +500, -20, -30, -60, -40, -30 => inflow=500, outflow=-180, net=320
    # Transfer USD leaves: -20 (split child), -80, +80 => transfer_net=-20
    usd_all_totals = {
        "asset_id": usd["id"],
        "asset": usd,
        "net": "320",
        "inflow": "500",
        "outflow": "-180",
        "transfer_net": "-20",
    }
    eur_totals = {
        "asset_id": eur["id"],
        "asset": eur,
        "net": "-15",
        "inflow": "0",
        "outflow": "-15",
        "transfer_net": "0",
    }
    assert by_asset[usd["id"]] == usd_all_totals
    assert by_asset[eur["id"]] == eur_totals

    # include_excluded is not a filter; like any unknown query parameter it is ignored.
    assert (
        api_client.get("/api/transactions?include_excluded=false&limit=2").json()
        == leaf_all
    )

    # Leaf view with transfer_status=none: transfers leave items, count, and totals.
    leaf_no_transfers = api_client.get("/api/transactions?transfer_status=none").json()
    assert leaf_no_transfers["total_count"] == 7
    assert not any(item["is_transfer"] for item in leaf_no_transfers["items"])
    assert _totals_map(leaf_no_transfers) == {
        usd["id"]: {**usd_all_totals, "transfer_net": "0"},
        eur["id"]: eur_totals,
    }

    # top_level view default: a matched split parent contributes all of its children.
    top_all = api_client.get("/api/transactions?view=top_level").json()
    assert top_all["total_count"] == 8
    assert _totals_map(top_all) == {usd["id"]: usd_all_totals, eur["id"]: eur_totals}

    # top_level view with transfer_status=none: drops the transfer rows, keeps both split parents
    # (each has a non-transfer child), and leaves their transfer children out of the totals.
    top_no_transfers = api_client.get(
        "/api/transactions?view=top_level&transfer_status=none"
    ).json()
    assert sorted(item["payee"] for item in top_no_transfers["items"]) == [
        "Bistro",
        "Employer 100%",
        "Mystery Shop",
        "Part Transfer",
        "Target",
        "Work Flight",
    ]
    assert _totals_map(top_no_transfers) == {
        usd["id"]: {**usd_all_totals, "transfer_net": "0"},
        eur["id"]: eur_totals,
    }

    # top_level view with transfer_status=unlinked: only the parent with an unlinked transfer child
    # matches, and it still contributes ALL of its children (-30 Reimbursable, -20 transfer).
    top_unlinked = api_client.get(
        "/api/transactions?view=top_level&transfer_status=unlinked"
    ).json()
    assert [item["id"] for item in top_unlinked["items"]] == [
        transfer_split_parent["id"]
    ]
    assert _totals_map(top_unlinked) == {
        usd["id"]: {
            "asset_id": usd["id"],
            "asset": usd,
            "net": "-30",
            "inflow": "0",
            "outflow": "-30",
            "transfer_net": "-20",
        }
    }

    # top_level search `q` matches child note AND escapes SQLite wildcards (% and _).
    q_child = api_client.get(
        "/api/transactions?view=top_level&q=groceries_special"
    ).json()
    assert [i["id"] for i in q_child["items"]] == [split_parent["id"]]
    q_pct = api_client.get("/api/transactions?q=100%25").json()
    assert len(q_pct["items"]) == 1
    assert q_pct["items"][0]["payee"] == "Employer 100%"

    # Tag match modes: all vs any.
    all_tags = api_client.get(
        f"/api/transactions?tag_id={t_a['id']}&tag_id={t_b['id']}&tag_match=all"
    ).json()
    assert all_tags["total_count"] == 1
    any_tags = api_client.get(
        f"/api/transactions?tag_id={t_a['id']}&tag_id={t_b['id']}&tag_match=any"
    ).json()
    assert any_tags["total_count"] == 2

    # Uncategorized filter excludes transfers and split parents.
    uncat = api_client.get("/api/transactions?uncategorized=true").json()
    assert uncat["total_count"] == 1
    assert uncat["items"][0]["payee"] == "Mystery Shop"

    # Sort modes with asset_id filter.
    asc = api_client.get(
        f"/api/transactions?asset_id={usd['id']}&sort=amount_asc"
    ).json()["items"]
    assert all(i["asset_id"] == usd["id"] for i in asc)
    assert [amount_to_scaled_int(i["amount"]) for i in asc] == sorted(
        amount_to_scaled_int(i["amount"]) for i in asc
    )


# ---------------------------------------------------------------------------
# Bulk Mutations: Atomicity, Propagation, No-Op, Validation
# ---------------------------------------------------------------------------


def test_bulk_mutations_atomicity_all_actions_and_noop(
    api_client: SyncAsgiClient,
) -> None:
    _setup_base_usd(api_client)
    acct1 = _create_account(api_client, "Checking")
    acct2 = _create_account(api_client, "Card")
    grp = _create_group(api_client, "Exp")
    cat = _create_category(api_client, grp["id"], "Food")
    t1 = _create_tag(api_client, "bulk-tag")

    tx1 = _create_tx(
        api_client, account_id=acct1["id"], date="2026-12-01", amount="-10"
    )
    tx2 = _create_tx(
        api_client, account_id=acct1["id"], date="2026-12-02", amount="-20"
    )
    paired = _create_tx(
        api_client,
        account_id=acct1["id"],
        transfer_account_id=acct2["id"],
        date="2026-12-03",
        amount="-50",
    )
    cp_id = paired["transfer_counterpart"]["transaction_id"]

    # Schema validation rejects missing or unrelated action fields.
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={"transaction_ids": [tx1["id"]], "action": "set_category"},
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tx1["id"]],
                "action": "soft_delete",
                "reviewed": True,
            },
        ).status_code
        == 422
    )

    # All-or-nothing: set_category with one valid tx and one transfer -> 422, ZERO commits, tx1 unchanged!
    c_before = _commit_count(api_client)
    bad = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [tx1["id"], paired["id"]],
            "action": "set_category",
            "category_id": cat["id"],
        },
    )
    assert bad.status_code == 422
    assert _commit_count(api_client) == c_before
    assert (
        api_client.get(f"/api/transactions/{tx1['id']}").json()["category_id"] is None
    )

    # set_category in ONE commit + full no-op returns commit_id=None, affected_count=0, 0 commits!
    res = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [tx1["id"], tx2["id"]],
            "action": "set_category",
            "category_id": cat["id"],
            "reason": "Categorize batch",
        },
    )
    assert res.status_code == 200
    assert res.json()["affected_count"] == 2
    assert res.json()["commit_id"] is not None

    c_before = _commit_count(api_client)
    noop = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [tx1["id"], tx2["id"]],
            "action": "set_category",
            "category_id": cat["id"],
        },
    )
    assert noop.status_code == 200
    assert noop.json() == {
        "commit_id": None,
        "affected_count": 0,
        "transaction_ids": [],
    }
    assert _commit_count(api_client) == c_before

    # add_tags, remove_tags, set_reviewed, set_status on split parent (propagates to children).
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tx1["id"]],
                "action": "add_tags",
                "tag_ids": [t1["id"]],
            },
        ).json()["affected_count"]
        == 1
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tx1["id"]],
                "action": "remove_tags",
                "tag_ids": [t1["id"]],
            },
        ).json()["affected_count"]
        == 1
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tx1["id"]],
                "action": "set_reviewed",
                "reviewed": True,
            },
        ).json()["affected_count"]
        == 1
    )

    api_client.put(
        f"/api/transactions/{tx2['id']}/splits",
        json={"splits": [{"amount": "-12"}, {"amount": "-8"}]},
    )
    status_res = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [tx2["id"]],
            "action": "set_status",
            "status": "reconciled",
        },
    )
    assert status_res.status_code == 200
    for ch in api_client.get(f"/api/transactions/{tx2['id']}").json()["splits"]:
        assert ch["status"] == "reconciled"

    # Bulk soft_delete of BOTH sides of a paired transfer + split parent in ONE commit!
    del_res = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [paired["id"], cp_id, tx2["id"]],
            "action": "soft_delete",
        },
    )
    assert del_res.status_code == 200
    assert del_res.json()["affected_count"] == 3
    assert (
        api_client.get(f"/api/transactions/{paired['id']}").json()["deleted_at"]
        is not None
    )
    assert api_client.get(f"/api/transactions/{cp_id}").json()["deleted_at"] is not None


# ---------------------------------------------------------------------------
# Per-Transaction History & Label Fallback
# ---------------------------------------------------------------------------


def test_transaction_history_union_shape_split_children_sibling_exclusion_and_fallback(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "history_unit.db"
    db_url = f"sqlite:///{db_path}"
    app = create_app(Settings(database_url=db_url))

    with SyncAsgiClient(app) as client:
        assert client.get("/api/transactions/99999/history").status_code == 404

        usd = _setup_base_usd(client)
        eur = _create_asset(client, "Euro", "EUR")
        acct1 = _create_account(client, "Checking")
        acct2 = _create_account(client, "Card")
        grp = _create_group(client, "FoodGrp")
        cat = _create_category(client, grp["id"], "Dining")
        tag = _create_tag(client, "receipt")

        tx1 = _create_tx(
            client,
            account_id=acct1["id"],
            date="2026-12-01",
            asset_id=usd["id"],
            amount="-50",
            category_id=cat["id"],
            tag_ids=[tag["id"]],
            reason="Initial tx",
        )
        sibling = _create_tx(
            client,
            account_id=acct1["id"],
            date="2026-12-01",
            asset_id=usd["id"],
            amount="-10",
            reason="Sibling tx",
        )

        # Change asset_id and amount before splitting so history shows asset labels and amount diffs.
        assert (
            client.patch(
                f"/api/transactions/{tx1['id']}",
                json={
                    "asset_id": eur["id"],
                    "amount": "-60",
                    "reason": "Switch to EUR",
                },
            ).status_code
            == 200
        )
        assert (
            client.patch(
                f"/api/transactions/{tx1['id']}",
                json={"asset_id": usd["id"], "amount": "-50", "reason": "Back to USD"},
            ).status_code
            == 200
        )

        # Bulk commit touching BOTH tx1 and sibling — tx1 history must strictly exclude sibling!
        client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tx1["id"], sibling["id"]],
                "action": "set_reviewed",
                "reviewed": True,
                "reason": "Bulk review",
            },
        )

        # Split tx1 into 2 children and attach tag to child 1.
        sp = client.put(
            f"/api/transactions/{tx1['id']}/splits",
            json={
                "splits": [
                    {
                        "amount": "-30",
                        "category_id": cat["id"],
                        "tag_ids": [tag["id"]],
                    },
                    {"amount": "-20", "is_transfer": True},
                ],
                "reason": "Split tx1",
            },
        ).json()
        child1_id = sp["splits"][0]["id"]
        child2_id = sp["splits"][1]["id"]

        # Link child2 as paired transfer with a tx on acct2.
        cp = _create_tx(client, account_id=acct2["id"], date="2026-12-01", amount="20")
        client.post(
            f"/api/transactions/{child2_id}/transfer-link",
            json={
                "counterpart_transaction_id": cp["id"],
                "reason": "Link child transfer",
            },
        )

        # Soft-delete tx1 (works for soft-deleted transactions too).
        client.delete(f"/api/transactions/{tx1['id']}?reason=Soft+delete")

        hist = client.get(f"/api/transactions/{tx1['id']}/history").json()
        assert (
            len(hist) == 7
        )  # delete, link child, split, bulk review, back to USD, switch to EUR, initial insert
        assert [e["commit_id"] for e in hist] == sorted(
            (e["commit_id"] for e in hist), reverse=True
        )

        # Verify strict discriminated union keys, omitted internal/timestamp fields, sibling exclusion.
        seen_targets: set[int] = set()
        found_transfer_label = False
        found_category_label = False
        found_asset_change = False
        found_amount_change = False
        found_tag_added = False
        for entry in hist:
            for change in entry["changes"]:
                seen_targets.add(change["target_transaction_id"])
                if change["kind"] == "transaction":
                    assert set(change.keys()) == {
                        "kind",
                        "target_transaction_id",
                        "is_split_child",
                        "op",
                        "fields",
                    }
                    assert "created_at" not in change["fields"]
                    assert "updated_at" not in change["fields"]
                    assert "deleted_with_parent" not in change["fields"]
                    if "reviewed" in change["fields"] and change["op"] == "update":
                        assert change["fields"]["reviewed"]["new"] is True
                        assert change["fields"]["reviewed"]["old"] is False
                    if "asset_id" in change["fields"] and change["op"] == "update":
                        val = change["fields"]["asset_id"]
                        if val["old"] == usd["id"] and val["new"] == eur["id"]:
                            assert val["old_label"] == "US Dollar"
                            assert val["new_label"] == "Euro"
                            found_asset_change = True
                    if "amount" in change["fields"] and change["op"] == "update":
                        val = change["fields"]["amount"]
                        if val["old"] == "-50" and val["new"] == "-60":
                            assert val["old_label"] is None
                            assert val["new_label"] is None
                            found_amount_change = True
                    if "category_id" in change["fields"]:
                        val = change["fields"]["category_id"]
                        if val["new"] == cat["id"]:
                            assert val["new_label"] == "FoodGrp / Dining"
                            found_category_label = True
                    if "transfer_transaction_id" in change["fields"]:
                        val = change["fields"]["transfer_transaction_id"]
                        if val["new"] == cp["id"]:
                            assert val["new_label"] == f"#{cp['id']} (Card)"
                            found_transfer_label = True
                else:
                    assert change["kind"] == "tag"
                    assert set(change.keys()) == {
                        "kind",
                        "target_transaction_id",
                        "is_split_child",
                        "op",
                        "tag_id",
                        "tag_name",
                    }
                    assert change["tag_name"] == "receipt"
                    if change["op"] == "added" and change["is_split_child"] is True:
                        found_tag_added = True

        assert sibling["id"] not in seen_targets
        assert cp["id"] not in seen_targets
        assert {tx1["id"], child1_id, child2_id}.issubset(seen_targets)
        assert found_category_label
        assert found_asset_change
        assert found_amount_change
        assert found_transfer_label
        assert found_tag_added

        # Now prove label fallback from ledger_patch when referenced rows are hard-deleted!
        factory = app.state.session_factory
        with (
            factory() as session,
            ledger_commit(
                session,
                actor="test",
                reason="Hard-delete referenced rows for fallback test",
            ),
        ):
            session.execute(text("DELETE FROM transaction_tag"))
            session.execute(text('DELETE FROM "transaction"'))
            session.execute(text("DELETE FROM tag"))
            session.execute(text("DELETE FROM category"))
            session.execute(text("DELETE FROM category_group"))
            session.execute(text("DELETE FROM account"))
            session.execute(text("DELETE FROM app_setting"))
            session.execute(text("DELETE FROM asset"))

        fallback_hist = client.get(f"/api/transactions/{tx1['id']}/history").json()
        assert len(fallback_hist) >= 7
        # Find initial insert commit and verify labels resolved from last-known ledger_patch!
        initial_entry = fallback_hist[-1]
        tx_insert = next(
            c
            for c in initial_entry["changes"]
            if c["kind"] == "transaction" and c["target_transaction_id"] == tx1["id"]
        )
        assert tx_insert["fields"]["account_id"]["new_label"] == "Checking"
        assert tx_insert["fields"]["asset_id"]["new_label"] == "US Dollar"
        assert tx_insert["fields"]["category_id"]["new_label"] == "FoodGrp / Dining"
        tag_insert = next(c for c in initial_entry["changes"] if c["kind"] == "tag")
        assert tag_insert["tag_name"] == "receipt"


# ---------------------------------------------------------------------------
# Seeding: Realistic & Empty Profiles + Idempotency
# ---------------------------------------------------------------------------


def test_seed_realistic_populates_all_transaction_scenarios_in_single_commit(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'seed_tx_realistic.db'}"
    settings = Settings(database_url=db_url)
    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        factory = build_session_factory(engine)
        with factory() as session:
            counts = seed_database(session, settings, profile="realistic")
            assert counts["category_groups"] >= 2
            assert counts["categories"] >= 5
            assert counts["tags"] >= 3
            assert counts["transactions"] >= 10
            assert counts["transaction_tags"] >= 5

            # Single commit #1!
            commits = session.scalars(select(LedgerCommit)).all()
            assert len(commits) == 1
            assert commits[0].id == 1

            groups = session.scalars(select(CategoryGroup)).all()
            assert {"Income", "Essentials"}.issubset({g.name for g in groups})
            cats = session.scalars(select(Category)).all()

            # Transactions cover every required scenario.
            txs = session.scalars(select(Transaction)).all()
            txs_by_id = {t.id: t for t in txs}
            accts_by_id = {a.id: a for a in session.scalars(select(Account)).all()}
            assets_by_name = {a.name: a for a in session.scalars(select(Asset)).all()}
            cats_by_id = {c.id: c for c in cats}

            usd_asset = assets_by_name["US Dollar"]
            eur_asset = assets_by_name["Euro"]
            assert eur_asset.symbol == "EUR"
            rates = session.scalars(select(AssetRate)).all()
            assert all(
                r.asset_id != eur_asset.id and r.quote_asset_id != eur_asset.id
                for r in rates
            )

            # Uncategorized & unreviewed
            assert any(
                t.category_id is None
                and not t.is_transfer
                and not t.is_split_parent
                and not t.reviewed
                and t.deleted_at is None
                for t in txs
            )
            # pending & reconciled
            assert any(t.status == "pending" for t in txs)
            assert any(t.status == "reconciled" for t in txs)
            # Paris Cafe de Flore uses Euro (-48.5); all other seeded transactions use US Dollar.
            paris_txs = [t for t in txs if t.payee == "Cafe de Flore"]
            assert len(paris_txs) == 1
            assert paris_txs[0].asset_id == eur_asset.id
            assert paris_txs[0].amount == "-48.5"
            assert all(
                t.asset_id == usd_asset.id for t in txs if t.id != paris_txs[0].id
            )
            # unlinked transfer
            assert any(t.is_transfer and t.transfer_transaction_id is None for t in txs)
            # paired transfer across Main Checking <-> Sapphire Reserve
            paired_legs = [t for t in txs if t.transfer_transaction_id is not None]
            assert len(paired_legs) >= 2
            paired_acct_names = {accts_by_id[t.account_id].name for t in paired_legs}
            assert {"Main Checking", "Sapphire Reserve"}.issubset(paired_acct_names)
            for leg in paired_legs:
                cp = txs_by_id[leg.transfer_transaction_id]
                assert cp.transfer_transaction_id == leg.id
                assert leg.amount == negate_amount(cp.amount)
            # Reimbursable is an ordinary category with a seeded transaction.
            assert any(
                t.category_id is not None
                and cats_by_id[t.category_id].name == "Reimbursable"
                for t in txs
            )
            # soft-deleted tx
            assert any(t.deleted_at is not None for t in txs)
            # same-sign split AND mixed-sign split
            split_parents = [t for t in txs if t.is_split_parent]
            assert len(split_parents) >= 2
            has_same_sign = False
            has_mixed_sign = False
            for sp in split_parents:
                children = [t for t in txs if t.parent_transaction_id == sp.id]
                assert len(children) >= 2
                assert sum(amount_to_scaled_int(c.amount) for c in children) == (
                    amount_to_scaled_int(sp.amount)
                )
                assert all(c.asset_id == sp.asset_id for c in children)
                signs = {amount_sign(c.amount) for c in children}
                if len(signs) == 1:
                    has_same_sign = True
                else:
                    has_mixed_sign = True
            assert has_same_sign
            assert has_mixed_sign

            # Holdings & snapshots untouched and intact.
            assert len(session.scalars(select(Holding)).all()) == 6
            assert len(session.scalars(select(HoldingSnapshot)).all()) == 12

            # Idempotent second run.
            assert seed_database(session, settings, profile="realistic") == {
                "skipped": 1
            }
            assert len(session.scalars(select(LedgerCommit)).all()) == 1
    finally:
        engine.dispose()


def test_archived_counterpart_guards_and_unsplit_variants(
    api_client: SyncAsgiClient,
) -> None:
    _setup_base_usd(api_client)
    acct1 = _create_account(api_client, "Active1")
    acct2 = _create_account(api_client, "ToArchive")
    paired = _create_tx(
        api_client,
        account_id=acct1["id"],
        transfer_account_id=acct2["id"],
        date="2026-12-01",
        amount="-50",
    )
    cp_id = paired["transfer_counterpart"]["transaction_id"]

    # Split parent with a child linked to acct2.
    parent = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-02",
        amount="-40",
        note="Keep or clear",
    )
    sp = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"amount": "-25"},
                {"amount": "-15", "is_transfer": True},
            ]
        },
    ).json()
    child_tr = sp["splits"][1]
    cp2 = _create_tx(api_client, account_id=acct2["id"], date="2026-12-02", amount="15")
    assert (
        api_client.post(
            f"/api/transactions/{child_tr['id']}/transfer-link",
            json={"counterpart_transaction_id": cp2["id"]},
        ).status_code
        == 200
    )

    # Archive acct2 -> unlinking/deleting/unsplitting/omitting transfer to acct2 must return 409!
    assert (
        api_client.patch(
            f"/api/accounts/{acct2['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert api_client.delete(f"/api/transactions/{paired['id']}").status_code == 409
    assert (
        api_client.delete(f"/api/transactions/{paired['id']}/transfer-link").status_code
        == 409
    )
    assert api_client.delete(f"/api/transactions/{parent['id']}").status_code == 409
    assert (
        api_client.post(f"/api/transactions/{parent['id']}/unsplit").status_code == 409
    )
    assert (
        api_client.put(
            f"/api/transactions/{parent['id']}/splits",
            json={"splits": [{"amount": "-20"}, {"amount": "-20"}]},
        ).status_code
        == 409
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={"transaction_ids": [paired["id"]], "action": "soft_delete"},
        ).status_code
        == 409
    )
    # GET still works for archived account transactions.
    assert api_client.get(f"/api/transactions/{cp_id}").status_code == 200

    # Unarchive acct2 -> unsplit with explicit note=null clears note and unlinks child_tr!
    assert (
        api_client.patch(
            f"/api/accounts/{acct2['id']}", json={"status": "active"}
        ).status_code
        == 200
    )
    unsplit = api_client.post(
        f"/api/transactions/{parent['id']}/unsplit", json={"note": None}
    )
    assert unsplit.status_code == 200
    assert unsplit.json()["is_split_parent"] is False
    assert unsplit.json()["note"] is None
    assert (
        api_client.get(f"/api/transactions/{cp2['id']}").json()[
            "transfer_transaction_id"
        ]
        is None
    )

    # Unsplit on non-split tx -> 422.
    assert (
        api_client.post(f"/api/transactions/{parent['id']}/unsplit").status_code == 422
    )


def test_top_level_deleted_resplit_pagination_and_bulk_edge_cases(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    acct = _create_account(api_client, "Checking")
    grp = _create_group(api_client, "Grp")
    c1 = _create_category(api_client, grp["id"], "Cat1")
    c2 = _create_category(api_client, grp["id"], "Cat2")
    c3 = _create_category(api_client, grp["id"], "Cat3")
    t1 = _create_tag(api_client, "t1")

    parent = _create_tx(
        api_client,
        account_id=acct["id"],
        date="2026-12-01",
        amount="-100",
        payee="Split",
    )
    sp1 = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {"amount": "-60", "category_id": c1["id"]},
                {"amount": "-40", "category_id": c2["id"]},
            ]
        },
    ).json()
    keep_id = sp1["splits"][0]["id"]
    # Re-split replacing c2 with c3, then soft-delete parent.
    sp2 = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "id": keep_id,
                    "amount": "-60",
                    "category_id": c1["id"],
                    "tag_ids": [t1["id"]],
                },
                {"amount": "-40", "category_id": c3["id"]},
            ]
        },
    ).json()
    child_id = sp2["splits"][0]["id"]

    # Bulk rules on split child and archived tags:
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [child_id],
                "action": "set_status",
                "status": "reconciled",
            },
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={"transaction_ids": [child_id], "action": "soft_delete"},
        ).status_code
        == 409
    )
    assert (
        api_client.patch(
            f"/api/tags/{t1['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    # Bulk add_tags when child_id ALREADY holds archived t1 is an idempotent no-op (0 commits).
    other_child_id = sp2["splits"][1]["id"]
    noop_arch = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [child_id],
            "action": "add_tags",
            "tag_ids": [t1["id"]],
        },
    )
    assert noop_arch.status_code == 200
    assert noop_arch.json() == {
        "commit_id": None,
        "affected_count": 0,
        "transaction_ids": [],
    }
    # Newly adding archived t1 to other_child_id fails atomically with 409!
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [child_id, other_child_id],
                "action": "add_tags",
                "tag_ids": [t1["id"]],
            },
        ).status_code
        == 409
    )
    # Removing an archived tag via bulk IS allowed!
    rem = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [child_id],
            "action": "remove_tags",
            "tag_ids": [t1["id"]],
        },
    )
    assert rem.status_code == 200
    assert rem.json()["affected_count"] == 1

    # Clearing category via bulk set_category with category_id=None works on regular/child, rejects transfer.
    tr = _create_tx(
        api_client,
        account_id=acct["id"],
        date="2026-12-02",
        amount="-5",
        is_transfer=True,
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [tr["id"]],
                "action": "set_category",
                "category_id": None,
            },
        ).status_code
        == 422
    )
    cleared = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [child_id],
            "action": "set_category",
            "category_id": None,
        },
    )
    assert cleared.status_code == 200
    assert api_client.get(f"/api/transactions/{child_id}").json()["category_id"] is None

    # Soft-delete parent -> top_level with include_deleted=true must NOT match superseded c2
    # and must NOT double-count superseded c2 in totals!
    assert api_client.delete(f"/api/transactions/{parent['id']}").status_code == 204
    by_c2 = api_client.get(
        f"/api/transactions?view=top_level&include_deleted=true&category_id={c2['id']}"
    ).json()
    assert by_c2["total_count"] == 0
    by_c3 = api_client.get(
        f"/api/transactions?view=top_level&include_deleted=true&category_id={c3['id']}"
    ).json()
    assert by_c3["total_count"] == 1
    assert _totals_map(by_c3)[usd["id"]]["outflow"] == "-100"

    # Pagination offset past total_count still returns accurate total_count & totals_by_asset!
    past_page = api_client.get(
        f"/api/transactions?view=top_level&include_deleted=true&category_id={c3['id']}&offset=50"
    ).json()
    assert past_page["items"] == []
    assert past_page["total_count"] == 1
    assert _totals_map(past_page)[usd["id"]]["outflow"] == "-100"

    # History limit bounds (1..200) and past split children visibility after unsplit.
    assert (
        api_client.get(f"/api/transactions/{parent['id']}/history?limit=0").status_code
        == 422
    )
    assert (
        api_client.get(
            f"/api/transactions/{parent['id']}/history?limit=201"
        ).status_code
        == 422
    )
    limited = api_client.get(f"/api/transactions/{parent['id']}/history?limit=2").json()
    assert len(limited) == 2

    assert (
        api_client.post(f"/api/transactions/{parent['id']}/restore").status_code == 200
    )
    assert (
        api_client.post(f"/api/transactions/{parent['id']}/unsplit").status_code == 200
    )
    after_unsplit_hist = api_client.get(
        f"/api/transactions/{parent['id']}/history"
    ).json()
    child_tag_removals = [
        ch
        for entry in after_unsplit_hist
        for ch in entry["changes"]
        if ch["kind"] == "tag"
        and ch["is_split_child"] is True
        and ch["op"] == "removed"
    ]
    assert len(child_tag_removals) == 1
    assert child_tag_removals[0]["tag_name"] == "t1"


def test_alembic_0003_upgrades_genuine_0002_legacy_db_with_existing_data(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_0002.db"
    db_url = f"sqlite:///{db_path}"
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url

    def _run_alembic(*args: str) -> None:
        subprocess.run(
            ["uv", "run", "--project", str(BACKEND_DIR), "alembic", *args],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )

    # Build a genuine pre-0003 (0002-only) database with existing account data.
    legacy_tables = {
        "ledger_commit",
        "ledger_patch",
        "_ledger_active_commit",
        "app_setting",
        "asset",
        "account",
        "holding",
        "holding_snapshot",
    }
    legacy_meta = MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in legacy_tables:
            table.to_metadata(legacy_meta)

    engine = build_engine(db_url)
    try:
        with engine.begin() as conn:
            legacy_meta.create_all(conn)
            install_ledger_triggers(conn, legacy_meta)
    finally:
        engine.dispose()

    _run_alembic("stamp", "0002_accounts_and_holdings")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "account" in tables
            assert "transaction" not in tables
            assert verify_ledger_triggers(conn) == []

        factory = build_session_factory(engine)
        with (
            factory() as session,
            ledger_commit(session, actor="test", reason="Pre-0003 account"),
        ):
            session.add(
                Account(
                    name="Legacy Checking",
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-01T00:00:00Z",
                )
            )
    finally:
        engine.dispose()

    # Upgrade genuine 0002 DB to 0003 (head), executing all 0003 op.create_table/create_index paths.
    _run_alembic("upgrade", "head")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            insp = inspect(conn)
            tables = set(insp.get_table_names())
            assert {
                "category_group",
                "category",
                "tag",
                "transaction",
                "transaction_tag",
            }.issubset(tables)

            tx_indexes = {idx["name"] for idx in insp.get_indexes("transaction")}
            # Redundant single-column prefix indexes must NOT exist.
            assert "ix_transaction_account_id" not in tx_indexes
            assert "ix_transaction_date" not in tx_indexes
            assert "ix_transaction_parent_transaction_id" not in tx_indexes
            # Non-redundant and composite indexes MUST exist.
            assert {
                "ix_transaction_asset_id",
                "ix_transaction_account_date_id",
                "ix_transaction_date_id",
                "ix_transaction_parent_deleted",
                "ix_transaction_category_id",
                "ix_transaction_deleted_at",
            }.issubset(tx_indexes)
            # Case-insensitive unique indexes created by 0003 exist in sqlite_master.
            all_indexes = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index'")
                )
            }
            assert "uq_category_group_name_lower" in all_indexes
            assert "uq_category_group_id_name_lower" in all_indexes
            assert "uq_tag_name_lower" in all_indexes
            assert verify_ledger_triggers(conn) == []

        factory = build_session_factory(engine)
        with factory() as session:
            legacy_acct = session.scalars(select(Account)).one()
            assert legacy_acct.name == "Legacy Checking"
            # Verify writing to the migrated transaction table works inside ledger_commit.
            with ledger_commit(session, actor="test", reason="Post-upgrade tx"):
                usd = Asset(
                    name="US Dollar",
                    symbol="USD",
                    created_at="2026-12-16T12:00:00Z",
                    updated_at="2026-12-16T12:00:00Z",
                )
                session.add(usd)
                session.flush()
                session.add(
                    Transaction(
                        account_id=legacy_acct.id,
                        date="2026-12-16",
                        asset_id=usd.id,
                        amount="-12.34",
                        created_at="2026-12-16T12:00:00Z",
                        updated_at="2026-12-16T12:00:00Z",
                    )
                )
    finally:
        engine.dispose()

    # Downgrade back to 0002 and re-upgrade to head; legacy account stays intact.
    _run_alembic("downgrade", "0002_accounts_and_holdings")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            assert "transaction" not in set(inspect(conn).get_table_names())
            assert verify_ledger_triggers(conn) == []
        factory = build_session_factory(engine)
        with factory() as session:
            assert session.scalars(select(Account)).one().name == "Legacy Checking"
    finally:
        engine.dispose()

    _run_alembic("upgrade", "head")
    engine = build_engine(db_url)
    try:
        with engine.connect() as conn:
            assert verify_ledger_triggers(conn) == []
    finally:
        engine.dispose()


def test_int64_overflow_guards_noop_resplit_uncategorized_false_and_bulk_archived_noop(
    api_client: SyncAsgiClient,
) -> None:
    _setup_base_usd(api_client)
    acct1 = _create_account(api_client, "Checking")
    acct2 = _create_account(api_client, "Savings")
    grp = _create_group(api_client, "Living")
    cat = _create_category(api_client, grp["id"], "Food")
    tag = _create_tag(api_client, "essential")

    # 1. offset > MAX_INT64 returns 422 (never 500 OverflowError).
    assert (
        api_client.get(f"/api/transactions?offset={MAX_INT64 + 1}").status_code == 422
    )
    assert api_client.get("/api/transactions?offset=-1").status_code == 422

    # 2. Max 38-digit paired transfer negates cleanly without int64 overflow!
    max_neg = "-" + "9" * 38
    max_tr = api_client.post(
        "/api/transactions",
        json={
            "account_id": acct1["id"],
            "transfer_account_id": acct2["id"],
            "date": "2026-12-01",
            "amount": max_neg,
        },
    )
    assert max_tr.status_code == 201
    assert max_tr.json()["transfer_counterpart"]["amount"] == "9" * 38

    # 3. Exact idempotent no-op PUT /splits (including equivalent decimals) creates 0 commits.
    parent = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-02",
        amount="-50",
        payee="Market",
    )
    first_split = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "amount": "-30",
                    "category_id": cat["id"],
                    "note": "Produce",
                    "tag_ids": [tag["id"]],
                },
                {"amount": "-20", "note": "Other"},
            ]
        },
    ).json()
    c1, c2 = first_split["splits"]
    commits_before = _commit_count(api_client)
    noop_split = api_client.put(
        f"/api/transactions/{parent['id']}/splits",
        json={
            "splits": [
                {
                    "id": c1["id"],
                    "amount": "-30.00",
                    "category_id": cat["id"],
                    "payee": "Market",
                    "note": "Produce",
                    "reviewed": False,
                    "tag_ids": [tag["id"]],
                },
                {
                    "id": c2["id"],
                    "amount": "-20.0",
                    "note": "Other",
                },
            ]
        },
    )
    assert noop_split.status_code == 200
    assert _commit_count(api_client) == commits_before
    assert noop_split.json()["updated_at"] == first_split["updated_at"]
    assert noop_split.json()["splits"][0]["updated_at"] == c1["updated_at"]
    assert noop_split.json()["splits"][1]["updated_at"] == c2["updated_at"]

    # 4. uncategorized=false in both view=leaf and view=top_level.
    uncat_reg = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-03",
        amount="-10",
        payee="Uncat",
    )
    tr_reg = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-04",
        amount="-15",
        payee="Transfer",
        is_transfer=True,
    )
    leaf_not_uncat = api_client.get(
        "/api/transactions?view=leaf&uncategorized=false"
    ).json()
    leaf_ids = {item["id"] for item in leaf_not_uncat["items"]}
    assert c1["id"] in leaf_ids
    assert tr_reg["id"] in leaf_ids
    assert c2["id"] not in leaf_ids
    assert uncat_reg["id"] not in leaf_ids

    top_not_uncat = api_client.get(
        "/api/transactions?view=top_level&uncategorized=false"
    ).json()
    top_ids = {item["id"] for item in top_not_uncat["items"]}
    assert parent["id"] in top_ids  # has categorized child c1
    assert tr_reg["id"] in top_ids
    assert uncat_reg["id"] not in top_ids

    # 5. Bulk set_category & add_tags idempotent no-op when already holding archived cat/tag,
    #    vs atomic 409 when any target does not already hold it!
    assert (
        api_client.patch(
            f"/api/categories/{cat['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )
    assert (
        api_client.patch(
            f"/api/tags/{tag['id']}", json={"status": "archived"}
        ).status_code
        == 200
    )

    commits_before = _commit_count(api_client)
    bulk_cat_noop = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [c1["id"]],
            "action": "set_category",
            "category_id": cat["id"],
        },
    )
    assert bulk_cat_noop.status_code == 200
    assert bulk_cat_noop.json() == {
        "commit_id": None,
        "affected_count": 0,
        "transaction_ids": [],
    }
    assert _commit_count(api_client) == commits_before

    bulk_tag_noop = api_client.post(
        "/api/transactions/bulk",
        json={
            "transaction_ids": [c1["id"]],
            "action": "add_tags",
            "tag_ids": [tag["id"]],
        },
    )
    assert bulk_tag_noop.status_code == 200
    assert bulk_tag_noop.json() == {
        "commit_id": None,
        "affected_count": 0,
        "transaction_ids": [],
    }
    assert _commit_count(api_client) == commits_before

    # Including uncat_reg (which does NOT have archived cat/tag) fails atomically with 409!
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [c1["id"], uncat_reg["id"]],
                "action": "set_category",
                "category_id": cat["id"],
            },
        ).status_code
        == 409
    )
    assert (
        api_client.post(
            "/api/transactions/bulk",
            json={
                "transaction_ids": [c1["id"], uncat_reg["id"]],
                "action": "add_tags",
                "tag_ids": [tag["id"]],
            },
        ).status_code
        == 409
    )
    assert _commit_count(api_client) == commits_before


def test_history_transfer_counterpart_hard_delete_label_fallback(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'transfer_fallback.db'}"
    app = create_app(Settings(database_url=db_url))
    with SyncAsgiClient(app) as client:
        _setup_base_usd(client)
        acct_a = _create_account(client, "Origin Checking")
        acct_b = _create_account(client, "Counterpart Vault")
        paired = _create_tx(
            client,
            account_id=acct_a["id"],
            transfer_account_id=acct_b["id"],
            date="2026-12-10",
            amount="-250",
            reason="Create paired transfer",
        )
        cp_id = paired["transfer_counterpart"]["transaction_id"]

        # Unlink then hard-delete the counterpart transaction AND its account to force patch fallback.
        assert (
            client.delete(f"/api/transactions/{paired['id']}/transfer-link").status_code
            == 200
        )
        factory = app.state.session_factory
        with (
            factory() as session,
            ledger_commit(
                session, actor="test", reason="Hard-delete counterpart tx and account"
            ),
        ):
            session.execute(text(f'DELETE FROM "transaction" WHERE id = {cp_id}'))
            session.execute(text(f"DELETE FROM account WHERE id = {acct_b['id']}"))

        hist = client.get(f"/api/transactions/{paired['id']}/history").json()
        transfer_labels: list[str] = []
        for entry in hist:
            for change in entry["changes"]:
                if (
                    change["kind"] == "transaction"
                    and "transfer_transaction_id" in change["fields"]
                ):
                    field = change["fields"]["transfer_transaction_id"]
                    for lbl in (field["old_label"], field["new_label"]):
                        if lbl is not None:
                            transfer_labels.append(lbl)
        assert f"#{cp_id} (Counterpart Vault)" in transfer_labels


def test_top_level_totals_pure_sql_scales_past_sqlite_variable_limit(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'top_level_scale.db'}"
    app = create_app(Settings(database_url=db_url))
    with SyncAsgiClient(app) as client:
        usd = _setup_base_usd(client)
        acct = _create_account(client, "HighVolume")
        grp = _create_group(client, "Expenses")
        category = _create_category(client, grp["id"], "Normal")

        # Insert 1,050 split parents + 2,100 children (past SQLite's classic 999 SQL variable limit).
        split_count = 1050
        now = "2026-12-15T12:00:00Z"
        factory = app.state.session_factory
        with (
            factory() as session,
            ledger_commit(session, actor="test", reason="Seed high-volume splits"),
        ):
            parents: list[Transaction] = []
            for idx in range(split_count):
                p = Transaction(
                    account_id=acct["id"],
                    is_split_parent=True,
                    date="2026-12-15",
                    asset_id=usd["id"],
                    amount="-10",
                    payee=f"Split #{idx}",
                    status="cleared",
                    reviewed=True,
                    created_at=now,
                    updated_at=now,
                )
                session.add(p)
                parents.append(p)
            session.flush()
            children: list[Transaction] = []
            for p in parents:
                children.append(
                    Transaction(
                        account_id=acct["id"],
                        parent_transaction_id=p.id,
                        is_split_parent=False,
                        date="2026-12-15",
                        asset_id=usd["id"],
                        amount="-6",
                        payee=p.payee,
                        category_id=category["id"],
                        status="cleared",
                        reviewed=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
                children.append(
                    Transaction(
                        account_id=acct["id"],
                        parent_transaction_id=p.id,
                        is_split_parent=False,
                        date="2026-12-15",
                        asset_id=usd["id"],
                        amount="-4",
                        payee=p.payee,
                        is_transfer=True,
                        status="cleared",
                        reviewed=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
            session.add_all(children)

        # Query view=top_level for all transfer statuses and with transfer_status=none.
        res_all = client.get("/api/transactions?view=top_level&limit=5&offset=0")
        assert res_all.status_code == 200
        body_all = res_all.json()
        assert body_all["total_count"] == split_count
        assert len(body_all["items"]) == 5
        assert _totals_map(body_all)[usd["id"]] == {
            "asset_id": usd["id"],
            "asset": usd,
            "net": str(-6 * split_count),
            "inflow": "0",
            "outflow": str(-6 * split_count),
            "transfer_net": str(-4 * split_count),
        }

        res_no_transfers = client.get(
            "/api/transactions?view=top_level&transfer_status=none&limit=5&offset=0"
        )
        assert res_no_transfers.status_code == 200
        body_no_transfers = res_no_transfers.json()
        assert body_no_transfers["total_count"] == split_count
        assert _totals_map(body_no_transfers)[usd["id"]] == {
            "asset_id": usd["id"],
            "asset": usd,
            "net": str(-6 * split_count),
            "inflow": "0",
            "outflow": str(-6 * split_count),
            "transfer_net": "0",
        }


# ---------------------------------------------------------------------------
# PR #8: Assets, Exact Decimal Amounts, Transfers, Filters, Sorting, Scale
# ---------------------------------------------------------------------------


def test_asset_defaulting_base_asset_changes_and_catalog_assets(
    api_client: SyncAsgiClient,
) -> None:
    acct = _create_account(api_client, "Checking")
    usd = _create_asset(api_client, "US Dollar", "USD")
    btc = _create_asset(api_client, "Bitcoin", "BTC")
    house = _create_asset(api_client, "123 Main St", None)

    # Without base_asset_id configured, omitted or null asset_id returns 422 and records no commit.
    commits_before = _commit_count(api_client)
    for body in (
        {"account_id": acct["id"], "date": "2026-12-01", "amount": "-10"},
        {
            "account_id": acct["id"],
            "date": "2026-12-01",
            "asset_id": None,
            "amount": "-10",
        },
    ):
        assert api_client.post("/api/transactions", json=body).status_code == 422
    assert _commit_count(api_client) == commits_before

    # Unknown or out-of-int64 asset_id returns 404.
    for unknown_id in (99999, MAX_INT64 + 1, MIN_INT64 - 1):
        assert (
            api_client.post(
                "/api/transactions",
                json={
                    "account_id": acct["id"],
                    "date": "2026-12-01",
                    "asset_id": unknown_id,
                    "amount": "-10",
                },
            ).status_code
            == 404
        )
    assert _commit_count(api_client) == commits_before

    # Explicit catalog asset accepted even with no base_asset_id and no holding on account.
    tx_btc = _create_tx(
        api_client,
        account_id=acct["id"],
        date="2026-12-01",
        asset_id=btc["id"],
        amount="0.00012345",
    )
    assert tx_btc["asset_id"] == btc["id"]
    assert tx_btc["asset"] == btc
    assert tx_btc["amount"] == "0.00012345"

    # Symbol-less catalog asset also accepted; account still has zero holdings.
    tx_house = _create_tx(
        api_client,
        account_id=acct["id"],
        date="2026-12-02",
        asset_id=house["id"],
        amount="1",
    )
    assert tx_house["asset_id"] == house["id"]
    assert api_client.get(f"/api/accounts/{acct['id']}").json()["holdings"] == []

    # Configure base_asset_id -> omitted and null asset_id default to base_asset_id.
    _set_base_asset(api_client, usd["id"])
    tx_omitted = _create_tx(
        api_client, account_id=acct["id"], date="2026-12-03", amount="-48.50"
    )
    tx_null = _create_tx(
        api_client,
        account_id=acct["id"],
        date="2026-12-04",
        asset_id=None,
        amount="-0",
    )
    assert tx_omitted["asset_id"] == usd["id"]
    assert tx_omitted["amount"] == "-48.5"
    assert tx_null["asset_id"] == usd["id"]
    assert tx_null["amount"] == "0"

    # Changing base_asset_id never alters existing transactions.
    _set_base_asset(api_client, btc["id"])
    assert (
        api_client.get(f"/api/transactions/{tx_omitted['id']}").json()["asset_id"]
        == usd["id"]
    )
    assert (
        api_client.get(f"/api/transactions/{tx_null['id']}").json()["asset_id"]
        == usd["id"]
    )

    # PATCH asset_id validation: null -> 422, unknown/out-of-int64 -> 404, removed fields -> 422.
    assert (
        api_client.patch(
            f"/api/transactions/{tx_omitted['id']}", json={"asset_id": None}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{tx_omitted['id']}", json={"amount": None}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{tx_omitted['id']}", json={"currency": "EUR"}
        ).status_code
        == 422
    )
    assert (
        api_client.patch(
            f"/api/transactions/{tx_omitted['id']}", json={"amount_cents": -100}
        ).status_code
        == 422
    )
    for unknown_id in (99999, MAX_INT64 + 1, MIN_INT64 - 1):
        assert (
            api_client.patch(
                f"/api/transactions/{tx_omitted['id']}", json={"asset_id": unknown_id}
            ).status_code
            == 404
        )


def test_exact_decimal_no_rounding_splits_transfers_and_wide_totals(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    eur = _create_asset(api_client, "Euro", "EUR")
    acct1 = _create_account(api_client, "Checking")
    acct2 = _create_account(api_client, "Savings")

    # 0.1 + 0.2 == 0.3 exact (split & totals).
    tx_03 = _create_tx(
        api_client, account_id=acct1["id"], date="2026-12-01", amount="0.3"
    )
    split_03 = api_client.put(
        f"/api/transactions/{tx_03['id']}/splits",
        json={"splits": [{"amount": "0.1"}, {"amount": "0.2"}]},
    )
    assert split_03.status_code == 200
    assert [c["amount"] for c in split_03.json()["splits"]] == ["0.1", "0.2"]

    listed_03 = api_client.get("/api/transactions").json()
    assert _totals_map(listed_03)[usd["id"]]["inflow"] == "0.3"
    assert _totals_map(listed_03)[usd["id"]]["net"] == "0.3"

    # 38-digit amounts and >38-digit totals without rounding or scientific notation.
    big = "99999999999999999999.999999999999999999"  # 38 total digits, 18 frac digits
    _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-02",
        asset_id=eur["id"],
        amount=big,
    )
    _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-03",
        asset_id=eur["id"],
        amount=big,
    )
    listed_wide = api_client.get(f"/api/transactions?asset_id={eur['id']}").json()
    eur_tot = _totals_map(listed_wide)[eur["id"]]
    assert eur_tot["inflow"] == "199999999999999999999.999999999999999998"
    assert eur_tot["net"] == "199999999999999999999.999999999999999998"
    assert "e" not in eur_tot["net"].lower()

    # Transfer edge cases: omitted primary asset resolves base_asset_id == explicit counterpart_asset_id.
    same_via_base = _create_tx(
        api_client,
        account_id=acct1["id"],
        transfer_account_id=acct2["id"],
        date="2026-12-04",
        amount="-12.34567890123456789",
        counterpart_asset_id=usd["id"],
    )
    assert same_via_base["asset_id"] == usd["id"]
    assert same_via_base["transfer_counterpart"]["asset_id"] == usd["id"]
    assert same_via_base["transfer_counterpart"]["amount"] == "12.34567890123456789"

    # Omitted primary asset with DIFFERENT explicit counterpart_asset_id requires counterpart_amount -> 422.
    assert (
        api_client.post(
            "/api/transactions",
            json={
                "account_id": acct1["id"],
                "transfer_account_id": acct2["id"],
                "date": "2026-12-04",
                "amount": "-10",
                "counterpart_asset_id": eur["id"],
            },
        ).status_code
        == 422
    )
    # Unknown or out-of-int64 counterpart_asset_id -> 404.
    for bad_cp_asset in (99999, MAX_INT64 + 1, MIN_INT64 - 1):
        assert (
            api_client.post(
                "/api/transactions",
                json={
                    "account_id": acct1["id"],
                    "transfer_account_id": acct2["id"],
                    "date": "2026-12-04",
                    "amount": "-10",
                    "counterpart_asset_id": bad_cp_asset,
                    "counterpart_amount": "10",
                },
            ).status_code
            == 404
        )
    # Same-asset non-opposite when primary defaulted from base_asset_id -> 422.
    assert (
        api_client.post(
            "/api/transactions",
            json={
                "account_id": acct1["id"],
                "transfer_account_id": acct2["id"],
                "date": "2026-12-04",
                "amount": "-10",
                "counterpart_asset_id": usd["id"],
                "counterpart_amount": "10.000000000000000001",
            },
        ).status_code
        == 422
    )
    # Linking existing transactions enforces the same rules (same-asset & cross-asset).
    a_usd = _create_tx(
        api_client,
        account_id=acct1["id"],
        date="2026-12-05",
        asset_id=usd["id"],
        amount="-10",
    )
    b_usd_mismatch = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-05",
        asset_id=usd["id"],
        amount="9.999999999999999999",
    )
    b_eur_same_sign = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-05",
        asset_id=eur["id"],
        amount="-9.2",
    )
    b_eur_ok = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-05",
        asset_id=eur["id"],
        amount="9.2",
    )
    b_zero = _create_tx(
        api_client,
        account_id=acct2["id"],
        date="2026-12-05",
        asset_id=eur["id"],
        amount="0",
    )
    for bad_cp in (b_usd_mismatch, b_eur_same_sign, b_zero):
        assert (
            api_client.post(
                f"/api/transactions/{a_usd['id']}/transfer-link",
                json={"counterpart_transaction_id": bad_cp["id"]},
            ).status_code
            == 422
        )
    ok_link = api_client.post(
        f"/api/transactions/{a_usd['id']}/transfer-link",
        json={"counterpart_transaction_id": b_eur_ok["id"]},
    )
    assert ok_link.status_code == 200
    assert ok_link.json()["transfer_counterpart"]["asset_id"] == eur["id"]
    assert ok_link.json()["transfer_counterpart"]["amount"] == "9.2"


def test_numeric_amount_filters_and_sorting_precision(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    acct = _create_account(api_client, "Checking")
    raw_amounts = [
        "-100",
        "-10.000000000000000001",
        "-10",
        "-9.5",
        "-9",
        "-0.000000000000000001",
        "0",
        "0.000000000000000001",
        "2",
        "9",
        "9.000000000000000001",
        "10",
        "10.000000000000000001",
        "100",
    ]
    # Insert out of order so sort must compute real numeric order, not insertion order.
    for idx, amt in enumerate(reversed(raw_amounts)):
        _create_tx(
            api_client,
            account_id=acct["id"],
            date=f"2026-12-{(idx % 28) + 1:02d}",
            asset_id=usd["id"],
            amount=amt,
        )

    asc = api_client.get("/api/transactions?sort=amount_asc&limit=50").json()["items"]
    assert [i["amount"] for i in asc] == raw_amounts

    desc = api_client.get("/api/transactions?sort=amount_desc&limit=50").json()["items"]
    assert [i["amount"] for i in desc] == list(reversed(raw_amounts))

    # Inclusive min_amount & max_amount across negative, zero, and positive boundaries.
    pos_window = api_client.get(
        "/api/transactions?min_amount=9.0&max_amount=10.00&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in pos_window] == ["9", "9.000000000000000001", "10"]

    neg_window = api_client.get(
        "/api/transactions?min_amount=-10&max_amount=-9&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in neg_window] == ["-10", "-9.5", "-9"]

    zero_min = api_client.get(
        "/api/transactions?min_amount=0&max_amount=2&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in zero_min] == ["0", "0.000000000000000001", "2"]

    neg_max_zero = api_client.get(
        "/api/transactions?min_amount=-9&max_amount=0&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in neg_max_zero] == [
        "-9",
        "-0.000000000000000001",
        "0",
    ]

    exact_zero = api_client.get(
        "/api/transactions?min_amount=-0.0&max_amount=0.0"
    ).json()["items"]
    assert [i["amount"] for i in exact_zero] == ["0"]


def test_38_digit_boundary_amount_filtering_and_sorting(
    api_client: SyncAsgiClient,
) -> None:
    usd = _setup_base_usd(api_client)
    acct = _create_account(api_client, "Boundary")
    neg_max38 = "-" + "9" * 38
    neg_near38 = "-" + "9" * 37 + "8"
    neg_20_18 = "-" + "9" * 20 + "." + "9" * 18
    pos_20_18 = "9" * 20 + "." + "9" * 18
    pos_near38 = "9" * 37 + "8"
    pos_max38 = "9" * 38
    ordered = [
        neg_max38,
        neg_near38,
        neg_20_18,
        "0",
        pos_20_18,
        pos_near38,
        pos_max38,
    ]
    for idx, amt in enumerate(reversed(ordered)):
        _create_tx(
            api_client,
            account_id=acct["id"],
            date=f"2026-12-{idx + 1:02d}",
            asset_id=usd["id"],
            amount=amt,
        )

    asc = api_client.get("/api/transactions?sort=amount_asc&limit=20").json()["items"]
    assert [i["amount"] for i in asc] == ordered

    desc = api_client.get("/api/transactions?sort=amount_desc&limit=20").json()["items"]
    assert [i["amount"] for i in desc] == list(reversed(ordered))

    neg_slice = api_client.get(
        f"/api/transactions?min_amount={neg_max38}&max_amount={neg_near38}&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in neg_slice] == [neg_max38, neg_near38]

    pos_slice = api_client.get(
        f"/api/transactions?min_amount={pos_near38}&max_amount={pos_max38}&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in pos_slice] == [pos_near38, pos_max38]

    mid_slice = api_client.get(
        f"/api/transactions?min_amount={neg_20_18}&max_amount={pos_20_18}&sort=amount_asc"
    ).json()["items"]
    assert [i["amount"] for i in mid_slice] == [neg_20_18, "0", pos_20_18]


def test_50k_transactions_listing_filters_sorting_and_exact_totals(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'scale_50k.db'}"
    app = create_app(Settings(database_url=db_url))
    with SyncAsgiClient(app) as client:
        usd = _setup_base_usd(client)
        eur = _create_asset(client, "Euro", "EUR")
        acct = _create_account(client, "BulkAcct")

        now = "2026-12-15T12:00:00Z"
        factory = app.state.session_factory
        rows: list[dict[str, Any]] = []
        # 25,000 USD rows of "0.1" + 25,000 EUR rows of "-0.2" + adjust a few edge values:
        # 24,998 * 0.1 + 9 + 10 = 2518.8 USD
        # 24,998 * -0.2 + -9 + -10 = -5018.6 EUR
        for i in range(24_998):
            rows.append(
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": usd["id"],
                    "amount": "0.1",
                    "created_at": now,
                    "updated_at": now,
                }
            )
            rows.append(
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": eur["id"],
                    "amount": "-0.2",
                    "created_at": now,
                    "updated_at": now,
                }
            )
        rows.extend(
            [
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": usd["id"],
                    "amount": "9",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": usd["id"],
                    "amount": "10",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": eur["id"],
                    "amount": "-9",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "account_id": acct["id"],
                    "date": "2026-12-15",
                    "asset_id": eur["id"],
                    "amount": "-10",
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
        assert len(rows) == 50_000

        with (
            factory() as session,
            ledger_commit(session, actor="test", reason="Bulk insert 50k rows"),
        ):
            session.execute(
                text(
                    'INSERT INTO "transaction" '
                    "(account_id, date, asset_id, amount, created_at, updated_at) "
                    "VALUES (:account_id, :date, :asset_id, :amount, :created_at, :updated_at)"
                ),
                rows,
            )

        res = client.get("/api/transactions?sort=amount_desc&limit=5")
        assert res.status_code == 200
        body = res.json()
        assert body["total_count"] == 50_000
        assert [i["amount"] for i in body["items"][:3]] == ["10", "9", "0.1"]
        assert [t["asset_id"] for t in body["totals_by_asset"]] == [
            eur["id"],
            usd["id"],
        ]
        totals = _totals_map(body)
        assert totals[usd["id"]]["net"] == "2518.8"
        assert totals[usd["id"]]["inflow"] == "2518.8"
        assert totals[usd["id"]]["outflow"] == "0"
        assert totals[eur["id"]]["net"] == "-5018.6"
        assert totals[eur["id"]]["outflow"] == "-5018.6"
        assert totals[eur["id"]]["inflow"] == "0"

        filtered = client.get(
            f"/api/transactions?asset_id={usd['id']}&min_amount=9&max_amount=10&sort=amount_asc"
        )
        assert filtered.status_code == 200
        f_body = filtered.json()
        assert f_body["total_count"] == 2
        assert [i["amount"] for i in f_body["items"]] == ["9", "10"]
        assert _totals_map(f_body)[usd["id"]]["net"] == "19"


def test_transactions_accept_unknown_asset_and_surface_is_unknown(
    api_client: SyncAsgiClient,
) -> None:
    usd = api_client.post(
        "/api/assets", json={"name": "US Dollar", "symbol": "USD"}
    ).json()
    unknown = api_client.post("/api/assets/unknown").json()
    acct1 = api_client.post("/api/accounts", json={"name": "Checking"}).json()
    acct2 = api_client.post("/api/accounts", json={"name": "Savings"}).json()

    # POST /api/transactions accepts unknown asset and surfaces asset.is_unknown == True.
    created_resp = api_client.post(
        "/api/transactions",
        json={
            "account_id": acct1["id"],
            "date": "2026-12-15",
            "asset_id": unknown["id"],
            "amount": "-42.50",
            "payee": "Mystery Merchant",
        },
    )
    assert created_resp.status_code == 201
    created = created_resp.json()
    assert created["asset_id"] == unknown["id"]
    assert created["asset"] == unknown
    assert created["asset"]["is_unknown"] is True

    # Paired transfer with unknown asset surfaces asset.is_unknown on both transaction and counterpart.
    transfer_resp = api_client.post(
        "/api/transactions",
        json={
            "account_id": acct1["id"],
            "transfer_account_id": acct2["id"],
            "date": "2026-12-16",
            "asset_id": unknown["id"],
            "amount": "-100",
        },
    )
    assert transfer_resp.status_code == 201
    transfer = transfer_resp.json()
    assert transfer["asset"]["is_unknown"] is True
    assert transfer["transfer_counterpart"]["asset"]["is_unknown"] is True

    # GET /api/transactions totals_by_asset includes asset.is_unknown == True.
    listed = api_client.get("/api/transactions").json()
    by_asset = {t["asset_id"]: t for t in listed["totals_by_asset"]}
    assert by_asset[unknown["id"]]["asset"]["is_unknown"] is True
    assert by_asset[unknown["id"]]["net"] == "-42.5"

    # PATCH /api/transactions/{id} can reassign from unknown -> USD and back -> unknown.
    patched_usd = api_client.patch(
        f"/api/transactions/{created['id']}",
        json={"asset_id": usd["id"], "reason": "Identify USD"},
    )
    assert patched_usd.status_code == 200
    assert patched_usd.json()["asset"] == usd
    assert patched_usd.json()["asset"]["is_unknown"] is False

    patched_back = api_client.patch(
        f"/api/transactions/{created['id']}",
        json={"asset_id": unknown["id"], "reason": "Revert to unknown"},
    )
    assert patched_back.status_code == 200
    assert patched_back.json()["asset"] == unknown
    assert patched_back.json()["asset"]["is_unknown"] is True
