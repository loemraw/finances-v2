"""Fresh installs and 0006 upgrades both acquire the tracked allocation graph."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from app.db import build_engine
from app.ledger import verify_ledger_triggers
from sqlalchemy import inspect, text


def test_funds_migration(tmp_path: Path) -> None:
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[2] / "backend/migrations"),
    )
    url = f"sqlite:///{tmp_path / 'funds.db'}"
    cfg.set_main_option("sqlalchemy.url", url)
    engine = build_engine(url)
    tables = {"fund", "allocation_pool", "fund_excluded_account", "allocation_edge"}
    try:
        for fresh in (True, False):
            if not fresh:
                command.downgrade(cfg, "0006_drop_account_category_flags")
                assert not tables.intersection(inspect(engine).get_table_names())
            command.upgrade(cfg, "0007_funds")
            with engine.connect() as conn:
                assert tables.issubset(inspect(conn).get_table_names())
                assert (
                    conn.scalar(text("SELECT version_num FROM alembic_version"))
                    == "0007_funds"
                )
                assert verify_ledger_triggers(conn) == []
                assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    finally:
        engine.dispose()
