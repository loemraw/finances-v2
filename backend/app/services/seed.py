"""Deterministic seed runner for local development, acceptance tests, and exploration.

All writes go through strict `ledger_commit()` transactions.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import Settings, get_settings
from ..db import Base, build_engine, build_session_factory
from ..ledger import install_ledger_triggers, ledger_commit
from ..models import Account, AppSetting, Asset, Holding, HoldingSnapshot


@dataclass(frozen=True)
class _SnapshotSeed:
    as_of: str
    quantity: str
    market_value_cents: int | None
    valuation_currency: str | None
    note: str | None = None


@dataclass(frozen=True)
class _HoldingSeed:
    asset_name: str
    notes: str | None
    snapshots: tuple[_SnapshotSeed, ...]


@dataclass(frozen=True)
class _AccountSeed:
    name: str
    institution_name: str | None
    mask: str | None
    status: Literal["active", "archived"]
    archived_at: str | None
    include_in_net_worth: bool
    notes: str | None
    holdings: tuple[_HoldingSeed, ...]


_SEED_CREATED_AT = "2026-11-01T12:00:00Z"

_REALISTIC_ASSETS: tuple[tuple[str, str | None, str | None], ...] = (
    ("US Dollar", "USD", "United States Dollar"),
    ("Vanguard Total Stock Market ETF", "VTI", "Total US stock market index ETF"),
    ("123 Main St", None, "Primary single-family residence"),
)

_REALISTIC_ACCOUNTS: tuple[_AccountSeed, ...] = (
    _AccountSeed(
        name="Main Checking",
        institution_name="Mercury",
        mask="4821",
        status="active",
        archived_at=None,
        include_in_net_worth=True,
        notes="Primary everyday checking account",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Checking cash balance",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="4850.25",
                        market_value_cents=485025,
                        valuation_currency="USD",
                        note="November checking balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="5420.5",
                        market_value_cents=542050,
                        valuation_currency="USD",
                        note="December checking balance",
                    ),
                ),
            ),
        ),
    ),
    _AccountSeed(
        name="Sapphire Reserve",
        institution_name="Chase",
        mask="9014",
        status="active",
        archived_at=None,
        include_in_net_worth=True,
        notes="Primary travel credit card liability",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Credit card balance owed (negative USD)",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="-612.4",
                        market_value_cents=-61240,
                        valuation_currency="USD",
                        note="November statement balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="-450",
                        market_value_cents=-45000,
                        valuation_currency="USD",
                        note="December current card balance",
                    ),
                ),
            ),
        ),
    ),
    _AccountSeed(
        name="Taxable Brokerage",
        institution_name="Vanguard",
        mask="7732",
        status="active",
        archived_at=None,
        include_in_net_worth=True,
        notes="Individual taxable investment account",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Settlement fund cash",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="1200",
                        market_value_cents=120000,
                        valuation_currency="USD",
                        note="November settlement balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="1850.75",
                        market_value_cents=185075,
                        valuation_currency="USD",
                        note="December settlement balance",
                    ),
                ),
            ),
            _HoldingSeed(
                asset_name="Vanguard Total Stock Market ETF",
                notes="Long-term index ETF shares",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="40.5",
                        market_value_cents=1154250,
                        valuation_currency="USD",
                        note="November ETF snapshot",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="42.125",
                        market_value_cents=1242688,
                        valuation_currency="USD",
                        note="December ETF snapshot",
                    ),
                ),
            ),
        ),
    ),
    _AccountSeed(
        name="Primary Residence",
        institution_name=None,
        mask=None,
        status="active",
        archived_at=None,
        include_in_net_worth=True,
        notes="Owner-occupied residential real estate",
        holdings=(
            _HoldingSeed(
                asset_name="123 Main St",
                notes="Full ownership stake",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-06-01T12:00:00Z",
                        quantity="1",
                        market_value_cents=64000000,
                        valuation_currency="USD",
                        note="Mid-year property valuation",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="1",
                        market_value_cents=65000000,
                        valuation_currency="USD",
                        note="Year-end property valuation",
                    ),
                ),
            ),
        ),
    ),
    _AccountSeed(
        name="Old Savings Account",
        institution_name="Ally Bank",
        mask="1102",
        status="archived",
        archived_at="2026-10-01T12:00:00Z",
        include_in_net_worth=False,
        notes="Closed after consolidating savings",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Historical savings balance prior to closure",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-09-01T12:00:00Z",
                        quantity="1500",
                        market_value_cents=150000,
                        valuation_currency="USD",
                        note="Pre-closure savings balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-10-01T12:00:00Z",
                        quantity="0",
                        market_value_cents=0,
                        valuation_currency="USD",
                        note="Transferred out before archiving",
                    ),
                ),
            ),
        ),
    ),
)


def seed_database(
    session: Session,
    _settings: Settings,
    *,
    profile: Literal["realistic", "empty"] = "realistic",
) -> dict[str, int]:
    """Populate baseline settings and manual account fixtures idempotently if empty."""
    if profile == "empty":
        return {
            "settings": 0,
            "assets": 0,
            "accounts": 0,
            "holdings": 0,
            "snapshots": 0,
        }

    existing_setting = session.scalar(select(AppSetting.key).limit(1))
    existing_asset = session.scalar(select(Asset.id).limit(1))
    existing_account = session.scalar(select(Account.id).limit(1))
    if existing_setting is not None or existing_asset is not None or existing_account is not None:
        return {"skipped": 1}

    holding_count = 0
    snapshot_count = 0

    with ledger_commit(
        session,
        actor="seed",
        reason=f"Initialize baseline data ({profile})",
        metadata={"profile": profile},
    ):
        session.add_all(
            [
                AppSetting(key="timezone", value="America/Los_Angeles"),
                AppSetting(key="currency", value="USD"),
            ]
        )

        assets_by_name: dict[str, Asset] = {}
        for asset_name, symbol, notes in _REALISTIC_ASSETS:
            asset = Asset(
                name=asset_name,
                symbol=symbol,
                notes=notes,
                created_at=_SEED_CREATED_AT,
                updated_at=_SEED_CREATED_AT,
            )
            session.add(asset)
            assets_by_name[asset_name] = asset
        session.flush()

        for acct_seed in _REALISTIC_ACCOUNTS:
            account_updated_at = acct_seed.archived_at or _SEED_CREATED_AT
            account = Account(
                name=acct_seed.name,
                source="manual",
                institution_name=acct_seed.institution_name,
                mask=acct_seed.mask,
                status=acct_seed.status,
                archived_at=acct_seed.archived_at,
                include_in_net_worth=acct_seed.include_in_net_worth,
                notes=acct_seed.notes,
                created_at=_SEED_CREATED_AT,
                updated_at=account_updated_at,
            )
            session.add(account)
            session.flush()

            for h_seed in acct_seed.holdings:
                latest_snap = max(
                    enumerate(h_seed.snapshots),
                    key=lambda pair: (pair[1].as_of, pair[0]),
                )[1]
                holding = Holding(
                    account_id=account.id,
                    asset_id=assets_by_name[h_seed.asset_name].id,
                    source="manual",
                    quantity=latest_snap.quantity,
                    market_value_cents=latest_snap.market_value_cents,
                    valuation_currency=latest_snap.valuation_currency,
                    as_of=latest_snap.as_of,
                    notes=h_seed.notes,
                    created_at=_SEED_CREATED_AT,
                    updated_at=latest_snap.as_of,
                )
                session.add(holding)
                session.flush()
                holding_count += 1

                for snap_seed in h_seed.snapshots:
                    session.add(
                        HoldingSnapshot(
                            holding_id=holding.id,
                            quantity=snap_seed.quantity,
                            market_value_cents=snap_seed.market_value_cents,
                            valuation_currency=snap_seed.valuation_currency,
                            as_of=snap_seed.as_of,
                            source="manual",
                            note=snap_seed.note,
                            created_at=snap_seed.as_of,
                        )
                    )
                    snapshot_count += 1

    return {
        "settings": 2,
        "assets": len(_REALISTIC_ASSETS),
        "accounts": len(_REALISTIC_ACCOUNTS),
        "holdings": holding_count,
        "snapshots": snapshot_count,
    }


def main() -> None:
    _ = models.__all__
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
