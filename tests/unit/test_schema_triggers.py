"""Mechanical schema invariant: every domain table must have strict ledger triggers installed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.db import build_engine
from app.ledger import verify_ledger_triggers
from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"


def test_alembic_head_installs_triggers_for_every_domain_table(tmp_path: Path) -> None:
    db_path = tmp_path / "migrated.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"

    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )

    engine = build_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            violations = verify_ledger_triggers(conn)
            assert violations == [], (
                "Database schema is missing strict ledger triggers. "
                "Call install_ledger_triggers() in your Alembic migration.\n"
                + "\n".join(violations)
            )

        # Prove verify_ledger_triggers catches an untracked table immediately.
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE rogue_untracked (id INTEGER PRIMARY KEY)"))
            caught = verify_ledger_triggers(conn)
            assert any("rogue_untracked" in msg for msg in caught)
    finally:
        engine.dispose()
