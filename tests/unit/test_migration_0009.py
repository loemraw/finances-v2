"""Fresh installs and 0008 upgrades both acquire the tracked, token-redacting Plaid tables."""

import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.db import Base, build_engine, build_session_factory
from app.ledger import install_ledger_triggers, ledger_commit, verify_ledger_triggers
from app.models import Account, Asset, Holding, PlaidAccount, PlaidItem
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import IntegrityError

TABLES = (
    "plaid_item",
    "plaid_account",
    "plaid_security",
    "plaid_holding",
    "plaid_transaction",
)
EARLY = "2025-01-01T00:00:00Z"
REV_0008 = "0008_unknown_asset"
REV_0009 = "0009_plaid_integration"


def _alembic_cfg(db_path: Path) -> Config:
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[2] / "backend/migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _plaid_ddl(conn: Connection) -> dict[tuple[str, str], str]:
    names = ", ".join(f"'{t}'" for t in TABLES)
    rows = conn.execute(
        text(
            "SELECT type, name, sql FROM sqlite_master "
            f"WHERE tbl_name IN ({names}) AND sql IS NOT NULL"
        )
    ).all()
    return {(row[0], row[1]): row[2] for row in rows}


def test_plaid_migration_matches_models_and_redacts_tokens(tmp_path: Path) -> None:
    migrated_path = tmp_path / "plaid.db"
    cfg = _alembic_cfg(migrated_path)
    engine = build_engine(f"sqlite:///{migrated_path}")
    models_engine = build_engine(f"sqlite:///{tmp_path / 'models.db'}")
    try:
        with models_engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        with models_engine.connect() as conn:
            expected_ddl = _plaid_ddl(conn)
        assert {name for kind, name in expected_ddl if kind == "table"} == set(TABLES)

        command.upgrade(cfg, REV_0009)
        with engine.connect() as conn:
            assert _plaid_ddl(conn) == expected_ddl
            assert verify_ledger_triggers(conn) == []

        command.downgrade(cfg, REV_0008)
        assert not set(TABLES).intersection(inspect(engine).get_table_names())
        with build_session_factory(engine)() as session:
            now = {"created_at": EARLY, "updated_at": EARLY}
            with ledger_commit(session, actor="test", reason="Seed 0008 state"):
                session.add(Asset(id=1, name="USD", symbol="USD", **now))
                session.add(Account(id=1, name="Checking", **now))
                session.flush()
                session.add(
                    Holding(id=1, account_id=1, asset_id=1, quantity="100", **now)
                )
        with engine.connect() as conn:
            commits_before = conn.scalar(text("SELECT COUNT(*) FROM ledger_commit"))

        command.upgrade(cfg, REV_0009)
        with engine.connect() as conn:
            assert (
                conn.scalar(text("SELECT version_num FROM alembic_version")) == REV_0009
            )
            assert _plaid_ddl(conn) == expected_ddl
            assert verify_ledger_triggers(conn) == []
            assert (
                conn.scalar(text("SELECT quantity FROM holding WHERE id = 1")) == "100"
            )
            assert (
                conn.scalar(text("SELECT COUNT(*) FROM ledger_commit"))
                == commits_before
            )

        with (
            pytest.raises(IntegrityError, match="ledger_commit"),
            engine.begin() as conn,
        ):
            conn.execute(
                text(
                    "INSERT INTO plaid_item (external_item_id, created_at, updated_at) "
                    f"VALUES ('item-x', '{EARLY}', '{EARLY}')"
                )
            )

        with build_session_factory(engine)() as session:
            now = {"created_at": EARLY, "updated_at": EARLY}
            with ledger_commit(session, actor="test", reason="Link item"):
                item = PlaidItem(
                    external_item_id="item-1",
                    access_token_encrypted="ciphertext-1",
                    **now,
                )
                session.add(item)
                session.flush()
                session.add(
                    PlaidAccount(
                        plaid_item_id=item.id,
                        account_id=1,
                        external_account_id="acc-1",
                        plaid_name="Checking",
                        plaid_type="depository",
                        **now,
                    )
                )
            with ledger_commit(session, actor="test", reason="Disconnect"):
                item.access_token_encrypted = None
                item.status = "disconnected"
            with (
                pytest.raises(IntegrityError, match="ck_plaid_item_status"),
                ledger_commit(session, actor="test", reason="Bad status"),
            ):
                item.status = "bogus"

        with engine.connect() as conn:
            patches = conn.execute(
                text(
                    "SELECT before_json, after_json FROM ledger_patch "
                    "WHERE table_name = 'plaid_item' ORDER BY id"
                )
            ).all()
        assert all("ciphertext-1" not in (b or "") + (a or "") for b, a in patches)
        assert json.loads(patches[0][1])["access_token_encrypted"] == "[REDACTED]"
        assert json.loads(patches[1][0])["access_token_encrypted"] == "[REDACTED:prev]"
        assert json.loads(patches[1][1])["access_token_encrypted"] is None

        command.downgrade(cfg, REV_0008)
        with engine.connect() as conn:
            assert not set(TABLES).intersection(inspect(conn).get_table_names())
            assert verify_ledger_triggers(conn) == []
            assert (
                conn.scalar(text("SELECT quantity FROM holding WHERE id = 1")) == "100"
            )
    finally:
        engine.dispose()
        models_engine.dispose()
