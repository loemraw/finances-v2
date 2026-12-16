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
from ..models import (
    Account,
    AppSetting,
    Asset,
    Category,
    CategoryGroup,
    Holding,
    HoldingSnapshot,
    Tag,
    Transaction,
    TransactionTag,
)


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


_SEED_CREATED_AT = "2026-01-01T12:00:00Z"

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


@dataclass(frozen=True)
class _CategorySeed:
    name: str
    exclude_from_totals: bool = False
    sort_order: int = 0


@dataclass(frozen=True)
class _CategoryGroupSeed:
    name: str
    kind: Literal["expense", "income"]
    sort_order: int
    categories: tuple[_CategorySeed, ...]


@dataclass(frozen=True)
class _SplitChildSeed:
    amount_cents: int
    category_name: str | None
    payee: str | None
    note: str | None
    reviewed: bool
    is_transfer: bool = False
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class _TransactionSeed:
    account_name: str
    date: str
    amount_cents: int
    currency: str
    payee: str | None
    note: str | None
    category_name: str | None
    status: Literal["pending", "cleared", "reconciled"]
    reviewed: bool
    is_transfer: bool = False
    deleted_at: str | None = None
    tags: tuple[str, ...] = ()
    splits: tuple[_SplitChildSeed, ...] = ()


_REALISTIC_CATEGORY_GROUPS: tuple[_CategoryGroupSeed, ...] = (
    _CategoryGroupSeed(
        name="Income",
        kind="income",
        sort_order=10,
        categories=(
            _CategorySeed(name="Salary", sort_order=10),
            _CategorySeed(name="Interest & Dividends", sort_order=20),
        ),
    ),
    _CategoryGroupSeed(
        name="Essentials",
        kind="expense",
        sort_order=20,
        categories=(
            _CategorySeed(name="Groceries", sort_order=10),
            _CategorySeed(name="Housing & Utilities", sort_order=20),
            _CategorySeed(name="Taxes", sort_order=30),
            _CategorySeed(name="Health & Benefits", sort_order=40),
        ),
    ),
    _CategoryGroupSeed(
        name="Lifestyle",
        kind="expense",
        sort_order=30,
        categories=(
            _CategorySeed(name="Dining", sort_order=10),
            _CategorySeed(name="Travel", sort_order=20),
            _CategorySeed(name="Shopping", sort_order=30),
        ),
    ),
    _CategoryGroupSeed(
        name="Pass-Through",
        kind="expense",
        sort_order=40,
        categories=(_CategorySeed(name="Reimbursable", exclude_from_totals=True, sort_order=10),),
    ),
)

_REALISTIC_TAGS: tuple[str, ...] = (
    "recurring",
    "reimbursable",
    "tax-deductible",
    "travel",
)

_REALISTIC_TRANSACTIONS: tuple[_TransactionSeed, ...] = (
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-01",
        amount_cents=350000,
        currency="USD",
        payee="Acme Corp Payroll",
        note="Bi-weekly paycheck net deposit",
        category_name=None,
        status="reconciled",
        reviewed=True,
        splits=(
            _SplitChildSeed(
                amount_cents=500000,
                category_name="Salary",
                payee="Acme Corp Payroll",
                note="Gross salary",
                reviewed=True,
                tags=("recurring",),
            ),
            _SplitChildSeed(
                amount_cents=-115000,
                category_name="Taxes",
                payee="Acme Corp Payroll",
                note="Federal and state withholding",
                reviewed=True,
                tags=("tax-deductible",),
            ),
            _SplitChildSeed(
                amount_cents=-35000,
                category_name="Health & Benefits",
                payee="Acme Corp Payroll",
                note="Health insurance and benefits",
                reviewed=True,
                tags=("recurring",),
            ),
        ),
    ),
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-03",
        amount_cents=-185000,
        currency="USD",
        payee="City Property Mgmt",
        note="December apartment rent",
        category_name="Housing & Utilities",
        status="reconciled",
        reviewed=True,
        tags=("recurring",),
    ),
    _TransactionSeed(
        account_name="Taxable Brokerage",
        date="2026-12-04",
        amount_cents=12550,
        currency="USD",
        payee="Vanguard VTI Dividend",
        note="Q4 ETF distribution",
        category_name="Interest & Dividends",
        status="cleared",
        reviewed=True,
        tags=("tax-deductible",),
    ),
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-05",
        amount_cents=-1500,
        currency="USD",
        payee="Duplicate Coffee Charge",
        note="Removed duplicate manual entry",
        category_name="Dining",
        status="cleared",
        reviewed=False,
        deleted_at="2026-12-06T12:00:00Z",
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-12-06",
        amount_cents=-14250,
        currency="USD",
        payee="Target",
        note="Weekend household and grocery run",
        category_name=None,
        status="cleared",
        reviewed=True,
        splits=(
            _SplitChildSeed(
                amount_cents=-8750,
                category_name="Groceries",
                payee="Target",
                note="Weekly produce and pantry",
                reviewed=True,
            ),
            _SplitChildSeed(
                amount_cents=-5500,
                category_name="Shopping",
                payee="Target",
                note="Kitchen supplies",
                reviewed=True,
            ),
        ),
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-12-08",
        amount_cents=-6420,
        currency="USD",
        payee="Osteria Mozza",
        note="Dinner with friends",
        category_name="Dining",
        status="cleared",
        reviewed=True,
        tags=("travel",),
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-12-09",
        amount_cents=-18900,
        currency="USD",
        payee="Delta Air Lines",
        note="Client conference flight - expense report submitted",
        category_name="Reimbursable",
        status="cleared",
        reviewed=True,
        tags=("reimbursable", "travel"),
    ),
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-11",
        amount_cents=-25000,
        currency="USD",
        payee="External Savings Transfer",
        note="Monthly transfer to external high-yield savings",
        category_name=None,
        status="cleared",
        reviewed=False,
        is_transfer=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-12-12",
        amount_cents=-4850,
        currency="EUR",
        payee="Cafe de Flore",
        note="Paris trip coffee and pastries",
        category_name="Travel",
        status="cleared",
        reviewed=True,
        tags=("travel",),
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-12-14",
        amount_cents=-3299,
        currency="USD",
        payee="Corner Market",
        note=None,
        category_name=None,
        status="pending",
        reviewed=False,
    ),
)


def seed_database(
    session: Session,
    _settings: Settings,
    *,
    profile: Literal["realistic", "empty"] = "realistic",
) -> dict[str, int]:
    """Populate baseline settings, accounts, categories, tags, and transactions idempotently."""
    if profile == "empty":
        return {
            "settings": 0,
            "assets": 0,
            "accounts": 0,
            "holdings": 0,
            "snapshots": 0,
            "category_groups": 0,
            "categories": 0,
            "tags": 0,
            "transactions": 0,
            "transaction_tags": 0,
        }

    existing_setting = session.scalar(select(AppSetting.key).limit(1))
    existing_asset = session.scalar(select(Asset.id).limit(1))
    existing_account = session.scalar(select(Account.id).limit(1))
    existing_group = session.scalar(select(CategoryGroup.id).limit(1))
    existing_category = session.scalar(select(Category.id).limit(1))
    existing_tag = session.scalar(select(Tag.id).limit(1))
    existing_tx = session.scalar(select(Transaction.id).limit(1))
    if any(
        item is not None
        for item in (
            existing_setting,
            existing_asset,
            existing_account,
            existing_group,
            existing_category,
            existing_tag,
            existing_tx,
        )
    ):
        return {"skipped": 1}

    holding_count = 0
    snapshot_count = 0
    category_count = 0
    transaction_count = 0
    transaction_tag_count = 0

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

        accounts_by_name: dict[str, Account] = {}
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
            accounts_by_name[acct_seed.name] = account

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

        categories_by_name: dict[str, Category] = {}
        for group_seed in _REALISTIC_CATEGORY_GROUPS:
            group = CategoryGroup(
                name=group_seed.name,
                kind=group_seed.kind,
                sort_order=group_seed.sort_order,
                status="active",
                archived_at=None,
                created_at=_SEED_CREATED_AT,
                updated_at=_SEED_CREATED_AT,
            )
            session.add(group)
            session.flush()
            for cat_seed in group_seed.categories:
                category = Category(
                    group_id=group.id,
                    name=cat_seed.name,
                    exclude_from_totals=cat_seed.exclude_from_totals,
                    sort_order=cat_seed.sort_order,
                    status="active",
                    archived_at=None,
                    created_at=_SEED_CREATED_AT,
                    updated_at=_SEED_CREATED_AT,
                )
                session.add(category)
                session.flush()
                categories_by_name[cat_seed.name] = category
                category_count += 1

        tags_by_name: dict[str, Tag] = {}
        for tag_name in _REALISTIC_TAGS:
            tag = Tag(
                name=tag_name,
                status="active",
                archived_at=None,
                created_at=_SEED_CREATED_AT,
                updated_at=_SEED_CREATED_AT,
            )
            session.add(tag)
            session.flush()
            tags_by_name[tag_name] = tag

        for tx_seed in _REALISTIC_TRANSACTIONS:
            tx_created = f"{tx_seed.date}T12:00:00Z"
            tx_updated = tx_seed.deleted_at or tx_created
            is_parent = bool(tx_seed.splits)
            tx = Transaction(
                account_id=accounts_by_name[tx_seed.account_name].id,
                parent_transaction_id=None,
                is_split_parent=is_parent,
                date=tx_seed.date,
                amount_cents=tx_seed.amount_cents,
                currency=tx_seed.currency,
                payee=tx_seed.payee,
                note=tx_seed.note,
                category_id=(
                    categories_by_name[tx_seed.category_name].id
                    if tx_seed.category_name is not None
                    else None
                ),
                status=tx_seed.status,
                reviewed=tx_seed.reviewed,
                is_transfer=tx_seed.is_transfer,
                transfer_transaction_id=None,
                source="manual",
                deleted_at=tx_seed.deleted_at,
                deleted_with_parent=False,
                created_at=tx_created,
                updated_at=tx_updated,
            )
            session.add(tx)
            session.flush()
            transaction_count += 1

            for tag_name in tx_seed.tags:
                session.add(TransactionTag(transaction_id=tx.id, tag_id=tags_by_name[tag_name].id))
                transaction_tag_count += 1

            for child_seed in tx_seed.splits:
                child = Transaction(
                    account_id=tx.account_id,
                    parent_transaction_id=tx.id,
                    is_split_parent=False,
                    date=tx.date,
                    amount_cents=child_seed.amount_cents,
                    currency=tx.currency,
                    payee=child_seed.payee,
                    note=child_seed.note,
                    category_id=(
                        categories_by_name[child_seed.category_name].id
                        if child_seed.category_name is not None
                        else None
                    ),
                    status=tx.status,
                    reviewed=child_seed.reviewed,
                    is_transfer=child_seed.is_transfer,
                    transfer_transaction_id=None,
                    source="manual",
                    deleted_at=None,
                    deleted_with_parent=False,
                    created_at=tx_created,
                    updated_at=tx_created,
                )
                session.add(child)
                session.flush()
                transaction_count += 1
                for tag_name in child_seed.tags:
                    session.add(
                        TransactionTag(transaction_id=child.id, tag_id=tags_by_name[tag_name].id)
                    )
                    transaction_tag_count += 1

        # Paired transfer across Main Checking <-> Sapphire Reserve.
        transfer_ts = "2026-12-10T12:00:00Z"
        checking_leg = Transaction(
            account_id=accounts_by_name["Main Checking"].id,
            parent_transaction_id=None,
            is_split_parent=False,
            date="2026-12-10",
            amount_cents=-45000,
            currency="USD",
            payee="Chase Card Autopay",
            note="Monthly credit card payment",
            category_id=None,
            status="cleared",
            reviewed=True,
            is_transfer=True,
            transfer_transaction_id=None,
            source="manual",
            deleted_at=None,
            deleted_with_parent=False,
            created_at=transfer_ts,
            updated_at=transfer_ts,
        )
        session.add(checking_leg)
        session.flush()

        card_leg = Transaction(
            account_id=accounts_by_name["Sapphire Reserve"].id,
            parent_transaction_id=None,
            is_split_parent=False,
            date="2026-12-10",
            amount_cents=45000,
            currency="USD",
            payee="Chase Card Autopay",
            note="Monthly credit card payment",
            category_id=None,
            status="cleared",
            reviewed=True,
            is_transfer=True,
            transfer_transaction_id=checking_leg.id,
            source="manual",
            deleted_at=None,
            deleted_with_parent=False,
            created_at=transfer_ts,
            updated_at=transfer_ts,
        )
        session.add(card_leg)
        session.flush()
        checking_leg.transfer_transaction_id = card_leg.id
        transaction_count += 2

    return {
        "settings": 2,
        "assets": len(_REALISTIC_ASSETS),
        "accounts": len(_REALISTIC_ACCOUNTS),
        "holdings": holding_count,
        "snapshots": snapshot_count,
        "category_groups": len(_REALISTIC_CATEGORY_GROUPS),
        "categories": category_count,
        "tags": len(_REALISTIC_TAGS),
        "transactions": transaction_count,
        "transaction_tags": transaction_tag_count,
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
