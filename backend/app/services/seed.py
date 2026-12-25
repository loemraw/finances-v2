"""Deterministic seed runner for local development, acceptance tests, and exploration.

All writes go through strict `ledger_commit()` transactions.

Dates and months are written as if seeding in December 2026, and `_shift` moves them to the
month of the actual seeding moment. `strftime` codes in notes are filled in from the moved date.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import Settings, get_settings
from ..db import Base, build_engine, build_session_factory
from ..ledger import install_ledger_triggers, ledger_commit
from ..models import (
    Account,
    AllocationEdge,
    AllocationPool,
    AppSetting,
    Asset,
    AssetRate,
    BudgetAmount,
    Category,
    CategoryGroup,
    Fund,
    FundExcludedAccount,
    Holding,
    HoldingSnapshot,
    Tag,
    Transaction,
    TransactionTag,
)
from ..validation import normalize_utc_timestamp, utc_now_iso


@dataclass(frozen=True)
class _SnapshotSeed:
    as_of: str
    quantity: str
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
    notes: str | None
    holdings: tuple[_HoldingSeed, ...]


_WRITTEN_FOR = datetime.fromisoformat("2026-12-01T00:00:00Z")
_SEED_CREATED_AT = "2026-01-01T12:00:00Z"

_BASE_ASSET_NAME = "US Dollar"

_REALISTIC_ASSETS: tuple[tuple[str, str | None, str | None], ...] = (
    (_BASE_ASSET_NAME, "USD", "United States Dollar"),
    ("Euro", "EUR", "Eurozone currency"),
    ("Vanguard Total Stock Market ETF", "VTI", "Total US stock market index ETF"),
    ("123 Main St", None, "Primary single-family residence"),
)


@dataclass(frozen=True)
class _RateSeed:
    asset_name: str
    as_of: str
    rate: str
    note: str


# Every seeded rate quotes into the base asset (US Dollar).
_REALISTIC_ASSET_RATES: tuple[_RateSeed, ...] = (
    _RateSeed("Vanguard Total Stock Market ETF", "2026-11-15T12:00:00Z", "285", "%B VTI close"),
    _RateSeed("Vanguard Total Stock Market ETF", "2026-12-15T12:00:00Z", "295", "%B VTI close"),
    _RateSeed("123 Main St", "2026-06-01T12:00:00Z", "640000", "Mid-year property valuation"),
    _RateSeed("123 Main St", "2026-12-15T12:00:00Z", "650000", "Year-end property valuation"),
)

_REALISTIC_ACCOUNTS: tuple[_AccountSeed, ...] = (
    _AccountSeed(
        name="Main Checking",
        institution_name="Mercury",
        mask="4821",
        status="active",
        archived_at=None,
        notes="Primary everyday checking account",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Checking cash balance",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="4850.25",
                        note="%B checking balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="5420.5",
                        note="%B checking balance",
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
        notes="Primary travel credit card liability",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Credit card balance owed (negative USD)",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="-612.4",
                        note="%B statement balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="-450",
                        note="%B current card balance",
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
        notes="Individual taxable investment account",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Settlement fund cash",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-11-15T12:00:00Z",
                        quantity="1200",
                        note="%B settlement balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="1850.75",
                        note="%B settlement balance",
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
                        note="%B ETF snapshot",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="42.125",
                        note="%B ETF snapshot",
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
        notes="Owner-occupied residential real estate",
        holdings=(
            _HoldingSeed(
                asset_name="123 Main St",
                notes="Full ownership stake",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-06-01T12:00:00Z",
                        quantity="1",
                        note="Mid-year ownership check",
                    ),
                    _SnapshotSeed(
                        as_of="2026-12-15T12:00:00Z",
                        quantity="1",
                        note="Year-end ownership check",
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
        notes="Closed after consolidating savings",
        holdings=(
            _HoldingSeed(
                asset_name="US Dollar",
                notes="Historical savings balance prior to closure",
                snapshots=(
                    _SnapshotSeed(
                        as_of="2026-09-01T12:00:00Z",
                        quantity="1500",
                        note="Pre-closure savings balance",
                    ),
                    _SnapshotSeed(
                        as_of="2026-10-01T12:00:00Z",
                        quantity="0",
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
    sort_order: int = 0


@dataclass(frozen=True)
class _CategoryGroupSeed:
    name: str
    sort_order: int
    categories: tuple[_CategorySeed, ...]


@dataclass(frozen=True)
class _SplitChildSeed:
    amount: str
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
    asset_name: str
    amount: str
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
        sort_order=10,
        categories=(
            _CategorySeed(name="Salary", sort_order=10),
            _CategorySeed(name="Interest & Dividends", sort_order=20),
        ),
    ),
    _CategoryGroupSeed(
        name="Essentials",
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
        sort_order=30,
        categories=(
            _CategorySeed(name="Dining", sort_order=10),
            _CategorySeed(name="Travel", sort_order=20),
            _CategorySeed(name="Shopping", sort_order=30),
        ),
    ),
    _CategoryGroupSeed(
        name="Pass-Through",
        sort_order=40,
        categories=(_CategorySeed(name="Reimbursable", sort_order=10),),
    ),
)

_REALISTIC_TAGS: tuple[str, ...] = (
    "recurring",
    "reimbursable",
    "tax-deductible",
    "travel",
)

_PAYCHECK_SPLITS: tuple[_SplitChildSeed, ...] = (
    _SplitChildSeed(
        amount="5000",
        category_name="Salary",
        payee="Acme Corp Payroll",
        note="Gross salary",
        reviewed=True,
        tags=("recurring",),
    ),
    _SplitChildSeed(
        amount="-1150",
        category_name="Taxes",
        payee="Acme Corp Payroll",
        note="Federal and state withholding",
        reviewed=True,
        tags=("tax-deductible",),
    ),
    _SplitChildSeed(
        amount="-350",
        category_name="Health & Benefits",
        payee="Acme Corp Payroll",
        note="Health insurance and benefits",
        reviewed=True,
        tags=("recurring",),
    ),
)

_REALISTIC_TRANSACTIONS: tuple[_TransactionSeed, ...] = (
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-01",
        asset_name="US Dollar",
        amount="3500",
        payee="Acme Corp Payroll",
        note="Bi-weekly paycheck net deposit",
        category_name=None,
        status="reconciled",
        reviewed=True,
        splits=_PAYCHECK_SPLITS,
    ),
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-12-03",
        asset_name="US Dollar",
        amount="-1850",
        payee="City Property Mgmt",
        note="%B apartment rent",
        category_name="Housing & Utilities",
        status="reconciled",
        reviewed=True,
        tags=("recurring",),
    ),
    _TransactionSeed(
        account_name="Taxable Brokerage",
        date="2026-12-04",
        asset_name="US Dollar",
        amount="125.5",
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
        asset_name="US Dollar",
        amount="-15",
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
        asset_name="US Dollar",
        amount="-142.5",
        payee="Target",
        note="Weekend household and grocery run",
        category_name=None,
        status="cleared",
        reviewed=True,
        splits=(
            _SplitChildSeed(
                amount="-87.5",
                category_name="Groceries",
                payee="Target",
                note="Weekly produce and pantry",
                reviewed=True,
            ),
            _SplitChildSeed(
                amount="-55",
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
        asset_name="US Dollar",
        amount="-64.2",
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
        asset_name="US Dollar",
        amount="-189",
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
        asset_name="US Dollar",
        amount="-250",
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
        asset_name="Euro",
        amount="-48.5",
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
        asset_name="US Dollar",
        amount="-32.99",
        payee="Corner Market",
        note=None,
        category_name=None,
        status="pending",
        reviewed=False,
    ),
    # The month before: complete, and entirely in US dollars.
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-11-01",
        asset_name="US Dollar",
        amount="3500",
        payee="Acme Corp Payroll",
        note="Bi-weekly paycheck net deposit",
        category_name=None,
        status="reconciled",
        reviewed=True,
        splits=_PAYCHECK_SPLITS,
    ),
    _TransactionSeed(
        account_name="Main Checking",
        date="2026-11-03",
        asset_name="US Dollar",
        amount="-1850",
        payee="City Property Mgmt",
        note="%B apartment rent",
        category_name="Housing & Utilities",
        status="reconciled",
        reviewed=True,
        tags=("recurring",),
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-06",
        asset_name="US Dollar",
        amount="-138.4",
        payee="Trader Joe's",
        note="Weekly groceries",
        category_name="Groceries",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-08",
        asset_name="US Dollar",
        amount="-24.5",
        payee="Blue Door Cafe",
        note="Sunday brunch",
        category_name="Dining",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-13",
        asset_name="US Dollar",
        amount="-152.75",
        payee="Whole Foods Market",
        note="Weekly groceries",
        category_name="Groceries",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Taxable Brokerage",
        date="2026-11-18",
        asset_name="US Dollar",
        amount="98.6",
        payee="Vanguard Settlement Fund",
        note="Monthly dividend",
        category_name="Interest & Dividends",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-20",
        asset_name="US Dollar",
        amount="-129.9",
        payee="Trader Joe's",
        note="Weekly groceries",
        category_name="Groceries",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-22",
        asset_name="US Dollar",
        amount="-31.8",
        payee="Golden Boy Pizza",
        note="Takeout dinner",
        category_name="Dining",
        status="reconciled",
        reviewed=True,
    ),
    _TransactionSeed(
        account_name="Sapphire Reserve",
        date="2026-11-27",
        asset_name="US Dollar",
        amount="-141.2",
        payee="Whole Foods Market",
        note="Weekly groceries",
        category_name="Groceries",
        status="reconciled",
        reviewed=True,
    ),
)


@dataclass(frozen=True)
class _BudgetTargetSeed:
    category_name: str
    amount: str
    month: str = "2026-11"
    applies: Literal["onward", "this_month"] = "onward"


# All in the base asset. Reimbursable has no target on purpose.
_REALISTIC_BUDGET_TARGETS: tuple[_BudgetTargetSeed, ...] = (
    _BudgetTargetSeed("Salary", "5000"),
    _BudgetTargetSeed("Interest & Dividends", "100"),
    _BudgetTargetSeed("Groceries", "-600"),
    _BudgetTargetSeed("Housing & Utilities", "-1850"),
    _BudgetTargetSeed("Taxes", "-1150"),
    _BudgetTargetSeed("Health & Benefits", "-350"),
    _BudgetTargetSeed("Dining", "-60"),
    _BudgetTargetSeed("Travel", "-100"),
    _BudgetTargetSeed("Travel", "-500", month="2026-12", applies="this_month"),
    _BudgetTargetSeed("Shopping", "0"),
)

_REALISTIC_FUNDS: tuple[str, ...] = ("Monthly Budget", "Car", "Retirement", "Down Payment")
_LONG_TERM_POOL_NAME = "Long-term investments"


def _shift(written: str, now: str) -> str:
    """Move a timestamp from around `_WRITTEN_FOR` to the same day around `now`, but never past it.

    Written days must exist in every month, so none may be later than the 28th.
    """
    moment, current = datetime.fromisoformat(written), datetime.fromisoformat(now)
    months = (current.year - _WRITTEN_FOR.year) * 12 + current.month - _WRITTEN_FOR.month
    years, month_index = divmod(moment.month - 1 + months, 12)
    moved = moment.replace(year=moment.year + years, month=month_index + 1)
    return min(moved, current).isoformat().replace("+00:00", "Z")


def _dated_note(note: str | None, timestamp: str) -> str | None:
    return None if note is None else datetime.fromisoformat(timestamp).strftime(note)


def _seed_budget_targets(
    session: Session, categories: dict[str, Category], base_asset: Asset, *, now: str
) -> None:
    created_at = _shift(_SEED_CREATED_AT, now)
    session.add_all(
        BudgetAmount(
            category_id=categories[target.category_name].id,
            asset_id=base_asset.id,
            month=_shift(f"{target.month}-01T00:00:00Z", now)[:7],
            applies=target.applies,
            amount=target.amount,
            created_at=created_at,
            updated_at=created_at,
        )
        for target in _REALISTIC_BUDGET_TARGETS
    )


def _seed_funds(
    session: Session, accounts: dict[str, Account], assets: dict[str, Asset], *, now: str
) -> None:
    created_at = _shift(_SEED_CREATED_AT, now)
    funds = {
        name: Fund(name=name, sort_order=order, created_at=created_at, updated_at=created_at)
        for order, name in enumerate(_REALISTIC_FUNDS)
    }
    pool = AllocationPool(name=_LONG_TERM_POOL_NAME, created_at=created_at, updated_at=created_at)
    session.add_all([*funds.values(), pool])
    session.flush()

    checking = accounts["Main Checking"].id
    usd = assets[_BASE_ASSET_NAME].id
    vti = assets["Vanguard Total Stock Market ETF"].id
    budget, car = funds["Monthly Budget"].id, funds["Car"].id
    rules = (
        AllocationEdge(
            source_account_id=checking,
            target_fund_id=budget,
            rule_kind="fixed",
            asset_id=usd,
            quantity="3000",
            priority=1,
        ),
        AllocationEdge(
            source_account_id=checking,
            target_fund_id=car,
            rule_kind="fixed",
            asset_id=usd,
            quantity="4000",
            priority=2,
        ),
        AllocationEdge(
            source_account_id=accounts["Sapphire Reserve"].id,
            target_fund_id=budget,
            rule_kind="remainder",
        ),
        AllocationEdge(
            source_account_id=accounts["Taxable Brokerage"].id,
            target_pool_id=pool.id,
            rule_kind="asset",
            asset_id=vti,
        ),
        AllocationEdge(
            source_pool_id=pool.id,
            target_fund_id=funds["Retirement"].id,
            rule_kind="percent",
            percent="70",
        ),
        AllocationEdge(
            source_pool_id=pool.id,
            target_fund_id=funds["Down Payment"].id,
            rule_kind="remainder",
        ),
    )
    for rule in rules:
        rule.created_at = rule.updated_at = created_at
        session.add(rule)
        session.flush()  # keeps ids in the order written
    session.add(
        FundExcludedAccount(account_id=accounts["Primary Residence"].id, created_at=created_at)
    )


def seed_database(
    session: Session,
    _settings: Settings,
    *,
    profile: Literal["realistic", "empty"] = "realistic",
    as_of: str | None = None,
) -> dict[str, int]:
    """Populate the baseline data, dated relative to `as_of` (default: now)."""
    if profile == "empty":
        return {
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

    existing_setting = session.scalar(select(AppSetting.key).limit(1))
    existing_asset = session.scalar(select(Asset.id).limit(1))
    existing_account = session.scalar(select(Account.id).limit(1))
    existing_group = session.scalar(select(CategoryGroup.id).limit(1))
    existing_category = session.scalar(select(Category.id).limit(1))
    existing_tag = session.scalar(select(Tag.id).limit(1))
    existing_tx = session.scalar(select(Transaction.id).limit(1))
    existing_fund = session.scalar(select(Fund.id).limit(1))
    existing_pool = session.scalar(select(AllocationPool.id).limit(1))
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
            existing_fund,
            existing_pool,
        )
    ):
        return {"skipped": 1}

    now = utc_now_iso() if as_of is None else normalize_utc_timestamp(as_of, field="as_of")
    seed_created_at = _shift(_SEED_CREATED_AT, now)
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
        assets_by_name: dict[str, Asset] = {}
        for asset_name, symbol, notes in _REALISTIC_ASSETS:
            asset = Asset(
                name=asset_name,
                symbol=symbol,
                notes=notes,
                created_at=seed_created_at,
                updated_at=seed_created_at,
            )
            session.add(asset)
            assets_by_name[asset_name] = asset
        session.flush()

        base_asset = assets_by_name[_BASE_ASSET_NAME]
        session.add_all(
            [
                AppSetting(key="timezone", value="America/Los_Angeles"),
                AppSetting(key="base_asset_id", value=str(base_asset.id)),
            ]
        )
        for rate_seed in _REALISTIC_ASSET_RATES:
            rate_as_of = _shift(rate_seed.as_of, now)
            session.add(
                AssetRate(
                    asset_id=assets_by_name[rate_seed.asset_name].id,
                    quote_asset_id=base_asset.id,
                    rate=rate_seed.rate,
                    as_of=rate_as_of,
                    source="manual",
                    note=_dated_note(rate_seed.note, rate_as_of),
                    created_at=rate_as_of,
                )
            )

        accounts_by_name: dict[str, Account] = {}
        for acct_seed in _REALISTIC_ACCOUNTS:
            archived_at = _shift(acct_seed.archived_at, now) if acct_seed.archived_at else None
            account = Account(
                name=acct_seed.name,
                source="manual",
                institution_name=acct_seed.institution_name,
                mask=acct_seed.mask,
                status=acct_seed.status,
                archived_at=archived_at,
                notes=acct_seed.notes,
                created_at=seed_created_at,
                updated_at=archived_at or seed_created_at,
            )
            session.add(account)
            session.flush()
            accounts_by_name[acct_seed.name] = account

            for h_seed in acct_seed.holdings:
                latest_snap = max(
                    enumerate(h_seed.snapshots),
                    key=lambda pair: (pair[1].as_of, pair[0]),
                )[1]
                latest_as_of = _shift(latest_snap.as_of, now)
                holding = Holding(
                    account_id=account.id,
                    asset_id=assets_by_name[h_seed.asset_name].id,
                    source="manual",
                    quantity=latest_snap.quantity,
                    as_of=latest_as_of,
                    notes=h_seed.notes,
                    created_at=seed_created_at,
                    updated_at=latest_as_of,
                )
                session.add(holding)
                session.flush()
                holding_count += 1

                for snap_seed in h_seed.snapshots:
                    snap_as_of = _shift(snap_seed.as_of, now)
                    session.add(
                        HoldingSnapshot(
                            holding_id=holding.id,
                            quantity=snap_seed.quantity,
                            as_of=snap_as_of,
                            source="manual",
                            note=_dated_note(snap_seed.note, snap_as_of),
                            created_at=snap_as_of,
                        )
                    )
                    snapshot_count += 1

        categories_by_name: dict[str, Category] = {}
        for group_seed in _REALISTIC_CATEGORY_GROUPS:
            group = CategoryGroup(
                name=group_seed.name,
                sort_order=group_seed.sort_order,
                status="active",
                archived_at=None,
                created_at=seed_created_at,
                updated_at=seed_created_at,
            )
            session.add(group)
            session.flush()
            for cat_seed in group_seed.categories:
                category = Category(
                    group_id=group.id,
                    name=cat_seed.name,
                    sort_order=cat_seed.sort_order,
                    status="active",
                    archived_at=None,
                    created_at=seed_created_at,
                    updated_at=seed_created_at,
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
                created_at=seed_created_at,
                updated_at=seed_created_at,
            )
            session.add(tag)
            session.flush()
            tags_by_name[tag_name] = tag

        for tx_seed in _REALISTIC_TRANSACTIONS:
            tx_created = _shift(f"{tx_seed.date}T12:00:00Z", now)
            deleted_at = _shift(tx_seed.deleted_at, now) if tx_seed.deleted_at else None
            is_parent = bool(tx_seed.splits)
            tx = Transaction(
                account_id=accounts_by_name[tx_seed.account_name].id,
                parent_transaction_id=None,
                is_split_parent=is_parent,
                date=tx_created[:10],
                asset_id=assets_by_name[tx_seed.asset_name].id,
                amount=tx_seed.amount,
                payee=tx_seed.payee,
                note=_dated_note(tx_seed.note, tx_created),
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
                deleted_at=deleted_at,
                deleted_with_parent=False,
                created_at=tx_created,
                updated_at=deleted_at or tx_created,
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
                    asset_id=tx.asset_id,
                    amount=child_seed.amount,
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
        transfer_ts = _shift("2026-12-10T12:00:00Z", now)
        checking_leg = Transaction(
            account_id=accounts_by_name["Main Checking"].id,
            parent_transaction_id=None,
            is_split_parent=False,
            date=transfer_ts[:10],
            asset_id=base_asset.id,
            amount="-450",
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
            date=transfer_ts[:10],
            asset_id=base_asset.id,
            amount="450",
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

        _seed_budget_targets(session, categories_by_name, base_asset, now=now)
        _seed_funds(session, accounts_by_name, assets_by_name, now=now)

    return {
        "settings": 2,
        "assets": len(_REALISTIC_ASSETS),
        "accounts": len(_REALISTIC_ACCOUNTS),
        "holdings": holding_count,
        "snapshots": snapshot_count,
        "asset_rates": len(_REALISTIC_ASSET_RATES),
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
    parser.add_argument("--as-of", help="UTC timestamp to seed as of (default: now)")
    args = parser.parse_args()

    settings = get_settings()
    engine = build_engine(settings.database_url)
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    factory = build_session_factory(engine)
    with factory() as session:
        counts = seed_database(session, settings, profile=args.profile, as_of=args.as_of)
    print(f"Seeded ({args.profile}): {counts}")


if __name__ == "__main__":
    main()
