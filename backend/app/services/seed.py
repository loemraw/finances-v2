"""Deterministic seed runner for local development, acceptance tests, and exploration.

All writes go through strict `ledger_commit()` transactions. Extend this runner with
domain fixtures (accounts, transactions, budgets, holdings) as features are designed.
"""

from __future__ import annotations

import argparse
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings, get_settings
from ..db import Base, build_engine, build_session_factory
from ..ledger import install_ledger_triggers, ledger_commit
from ..models import AppSetting


def seed_database(
    session: Session,
    _settings: Settings,
    *,
    profile: Literal["realistic", "empty"] = "realistic",
) -> dict[str, int]:
    """Populate baseline settings idempotently if empty; returns counts of created rows."""
    if profile == "empty":
        return {"settings": 0}

    existing = session.scalar(select(AppSetting.key).limit(1))
    if existing is not None:
        return {"skipped": 1}

    with ledger_commit(
        session,
        actor="seed",
        reason=f"Initialize baseline settings ({profile})",
        metadata={"profile": profile},
    ):
        session.add_all(
            [
                AppSetting(key="timezone", value="America/Los_Angeles"),
                AppSetting(key="currency", value="USD"),
            ]
        )
    return {"settings": 2}


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed finances-v2 database deterministically.")
    parser.add_argument("--profile", choices=["realistic", "empty"], default="realistic")
    args = parser.parse_args()

    settings = get_settings()
    engine = build_engine(settings.database_url)
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    factory = build_session_factory(engine)
    with factory() as session:
        counts = seed_database(session, settings, profile=args.profile)
    print(f"Seeded ({args.profile}): {counts}")


if __name__ == "__main__":
    main()
