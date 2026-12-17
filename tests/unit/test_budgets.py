"""Monthly budget validation, target ownership, ledger history and valuation."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from decimal import localcontext
from pathlib import Path

import pytest
from app.db import Base, build_engine, build_session_factory
from app.ledger import install_ledger_triggers, ledger_commit
from app.models import (
    Account,
    Asset,
    BudgetAmount,
    Category,
    CategoryGroup,
    Transaction,
)
from app.schemas import (
    AccountUpdateIn,
    AssetRateCreateIn,
    BudgetAccountSettingIn,
    BudgetTargetFields,
    BudgetTargetIn,
    BudgetTargetsIn,
    CategoryGroupUpdateIn,
    CategoryUpdateIn,
)
from app.services import (
    accounts,
    asset_rates,
    budget_report,
    budgets,
    categories,
    system,
)
from app.services.errors import ConflictError, DomainValidationError, NotFoundError
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy.orm import Session

MONTH = "2028-02"
NOW = "2028-02-01T12:00:00Z"
STAMPS = {"created_at": NOW, "updated_at": NOW}


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[Session]:
    engine = build_engine(f"sqlite:///{tmp_path / 'test.db'}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn)
        with build_session_factory(engine)() as session:
            with ledger_commit(session, actor="test", reason="Setup"):
                for i, name in enumerate(["USD", "EUR", "ETH", "CAD", "JPY"], 1):
                    session.add(Asset(id=i, name=name, **STAMPS))
                session.add_all(
                    [
                        Account(id=1, name="Cash", **STAMPS),
                        Account(id=2, name="Card", **STAMPS),
                        CategoryGroup(id=1, name="Home", kind="expense", **STAMPS),
                        CategoryGroup(id=2, name="Work", kind="income", **STAMPS),
                        CategoryGroup(id=3, name="auto", kind="expense", **STAMPS),
                        CategoryGroup(id=4, name="Travel", kind="expense", **STAMPS),
                    ]
                )
                session.flush()
                for i, group, name in [
                    (1, 1, "Rent"),
                    (2, 1, "food"),
                    (3, 2, "Pay"),
                    (4, 3, "Fuel"),
                    (5, 4, "Flights"),
                ]:
                    session.add(Category(id=i, group_id=group, name=name, **STAMPS))
            yield session
    finally:
        engine.dispose()


@pytest.fixture()
def usd(db: Session) -> Session:
    system.upsert_setting(db, key="base_asset_id", value="1")
    return db


def _baseline(
    amount: str, asset_id: int | None = None, *, clear: bool = False
) -> BudgetTargetFields:
    return BudgetTargetFields(
        applies="onward", amount=amount, asset_id=asset_id, clear_future=clear
    )


def _once(amount: str) -> BudgetTargetFields:
    return BudgetTargetFields(applies="this_month", amount=amount)


def _tx(
    db: Session,
    amount: str,
    category: int | None,
    *,
    day: str = "2028-02-01",
    asset: int = 1,
    account: int = 1,
    **fields: object,
) -> Transaction:
    tx = Transaction(
        account_id=account,
        category_id=category,
        asset_id=asset,
        date=day,
        amount=amount,
        **fields,
        **STAMPS,
    )
    db.add(tx)
    return tx


def _rate(db: Session, asset_id: int, quote: int, value: str, at: str) -> None:
    asset_rates.create_asset_rate(
        db, asset_id, AssetRateCreateIn(quote_asset_id=quote, rate=value, as_of=at)
    )


@pytest.mark.parametrize(
    "month",
    [
        "2028-2",
        " 2028-02",
        "2028-02\n",
        "２０２８-02",
        "1899-12",
        "2028-00",
        "2028-13",
        "10000-01",
        "2028-02-01",
    ],
)
def test_invalid_month(month: str) -> None:
    with pytest.raises(DomainValidationError):
        budgets.validate_month(month)


@pytest.mark.parametrize(
    "amount", [1, False, None, "-0", "-0.01", "1e-19", "9" * 39, "Inf", "1_000", "NaN"]
)
def test_invalid_amount(amount: object) -> None:
    with pytest.raises(ValidationError):
        BudgetTargetIn.model_validate({"amount": amount, "applies": "onward"})


def test_validate_inputs_before_writes() -> None:
    valid = {"amount": " +0500.000 ", "applies": "onward"}
    assert BudgetTargetIn.model_validate(valid).amount == "500"
    for invalid in [
        {"applies": "this_month", "clear_future": True},
        {"applies": "forever"},
        {"asset_id": True},
        {"clear_future": 1},
        {"clear_future": None},
        {"reason": None},
        {"reason": " "},
        {"income": "20"},
    ]:
        with pytest.raises(ValidationError):
            BudgetTargetIn.model_validate(valid | invalid)
    entry = {"category_id": 1, **valid}
    for targets in ([], [entry, entry], [entry | {"category_id": False}]):
        with pytest.raises(ValidationError):
            BudgetTargetsIn.model_validate({"targets": targets})
    with pytest.raises(ValidationError):
        BudgetAccountSettingIn.model_validate({"included": 0})


def test_budget_request_defaults_are_optional_and_non_nullable() -> None:
    target = {"amount": "1", "applies": "onward"}
    bulk = {"targets": [target | {"category_id": 1}]}
    setting = BudgetAccountSettingIn.model_validate({"included": True})
    single = BudgetTargetIn.model_validate(target)
    many = BudgetTargetsIn.model_validate(bulk)
    assert setting.reason == "Update budget account inclusion"
    assert single.reason == "Set budget target" and not single.clear_future
    assert many.reason == "Set budget targets" and not many.targets[0].clear_future
    with pytest.raises(ValidationError):
        BudgetAccountSettingIn.model_validate({"included": True, "reason": None})
    with pytest.raises(ValidationError):
        BudgetTargetsIn.model_validate(bulk | {"reason": None})


def test_no_base_and_bounds(db: Session) -> None:
    with pytest.raises(DomainValidationError):
        budget_report.get_monthly_budget(db, MONTH)
    with pytest.raises(DomainValidationError):
        budgets.set_targets(db, MONTH, {1: _baseline("1")}, reason="Invalid")
    with pytest.raises(NotFoundError):
        budget_report.get_monthly_budget(db, MONTH, quote_asset_id=2**64)
    budgets.set_targets(db, "1900-01", {1: _baseline("10", 2)}, reason="Early")
    _rate(db, 2, 1, "1.5", "1900-01-31T23:59:59Z")
    with ledger_commit(db, actor="test", reason="December"):
        _tx(db, "-4", 1, day="9999-12-31")
    month = budget_report.get_monthly_budget(db, "9999-12", quote_asset_id=1)
    assert month.summary.planned_expense == "15"
    assert month.summary.remaining_expense == "11"
    assert month.categories[2].baseline_effective_from == "1900-01"


def test_baseline_override_asset_replacement_and_bulk_clear(usd: Session) -> None:
    initial = budgets.set_targets(
        usd, MONTH, {2: _once("100"), 1: _baseline(".5e2")}, reason="First"
    )
    assert [row.category_id for row in initial] == [2, 1]
    assert initial[0].baseline_effective_from is None
    assert initial[1].target_amount == "50"
    first = system.list_ledger_commits(usd)[0]
    assert first.reason == "First" and first.patch_count == 2
    budgets.set_targets(usd, MONTH, {1: _baseline("50.0")}, reason="No change")
    assert system.list_ledger_commits(usd)[0] == first

    budgets.set_targets(
        usd, "2028-03", {1: _baseline("50"), 2: _baseline("42")}, reason="Later"
    )
    budgets.set_targets(usd, "2028-03", {1: _once("12000")}, reason="Override")
    budgets.set_targets(usd, MONTH, {1: _baseline("70", 2)}, reason="Reprice")
    assert system.list_ledger_commits(usd)[0].patches[0].op == "update"
    march = budgets.resolve_targets(usd, "2028-03", {1})[1]
    assert march.target_source == "this_month" and march.target_amount == "12000"
    assert march.baseline_effective_from == "2028-03"
    assert budgets.resolve_targets(usd, "2028-04", {1})[1].target_amount == "50"
    assert budgets.resolve_targets(usd, "2028-01", {1})[1].target_asset_id is None
    budgets.set_targets(usd, MONTH, {1: _once("22")}, reason="One-time")

    budgets.set_targets(usd, MONTH, {1: _baseline("70", 2, clear=True)}, reason="Reset")
    reset = system.list_ledger_commits(usd)[0]
    assert reset.reason == "Reset"
    assert [patch.op for patch in reset.patches] == ["delete"] * 3
    april = budgets.resolve_targets(usd, "2028-04", {1, 2})
    assert (april[1].target_asset_id, april[1].target_amount) == (2, "70")
    assert april[2].target_amount == "42"
    budgets.set_targets(
        usd, MONTH, {1: _baseline("70", 2, clear=True)}, reason="Still reset"
    )
    assert system.list_ledger_commits(usd)[0] == reset


def test_override_reversion_and_defaults(usd: Session) -> None:
    budgets.set_targets(usd, MONTH, {1: _baseline("50")}, reason="Base")
    budgets.set_targets(usd, MONTH, {1: _once("0"), 2: _once("8")}, reason="Overrides")
    budgets.delete_override(usd, MONTH, 1, reason="Revert")
    budgets.delete_override(usd, MONTH, 2, reason="Reset")
    head = system.list_ledger_commits(usd)[0]
    budgets.delete_override(usd, MONTH, 1, reason="Repeat")
    assert system.list_ledger_commits(usd)[0] == head
    targets = budgets.resolve_targets(usd, MONTH, {1, 2})
    assert targets[1].target_amount == "50"
    assert targets[1].baseline_effective_from == MONTH
    assert targets[2].target_source == "default_zero"
    assert targets[2].target_amount == "0" and targets[2].target_asset_id is None


def test_invalid_entry_leaves_all_targets_and_history_intact(usd: Session) -> None:
    categories.update_category(usd, 4, CategoryUpdateIn(status="archived"))
    categories.update_category_group(usd, 4, CategoryGroupUpdateIn(status="archived"))
    budgets.set_targets(usd, "2028-03", {1: _baseline("200")}, reason="Existing")
    before = system.list_ledger_commits(usd)
    for key, item, error in [
        (2, _baseline("20", 999), NotFoundError),
        (3, _once("20"), DomainValidationError),
        (4, _once("20"), ConflictError),
        (5, _once("20"), ConflictError),
        (2**64, _once("20"), NotFoundError),
    ]:
        with pytest.raises(error):
            budgets.set_targets(
                usd, MONTH, {1: _baseline("11", clear=True), key: item}, reason="Batch"
            )
        assert system.list_ledger_commits(usd) == before
        assert usd.scalars(select(BudgetAmount)).one().amount == "200"


def test_reclassification_guards_include_zero_but_ignore_transactions(
    usd: Session,
) -> None:
    budgets.set_targets(usd, "2099-01", {1: _once("0")}, reason="Zero target")
    with ledger_commit(usd, actor="test", reason="Actuals only"):
        _tx(usd, "-10", 2)
        _tx(usd, "-10", 4)
    before = system.list_ledger_commits(usd)
    with pytest.raises(ConflictError):
        categories.update_category_group(usd, 1, CategoryGroupUpdateIn(kind="income"))
    with pytest.raises(ConflictError):
        categories.update_category(usd, 1, CategoryUpdateIn(group_id=2))
    assert system.list_ledger_commits(usd) == before
    assert categories.get_category(usd, 1).group_id == 1
    assert categories.get_category_group(usd, 1).kind == "expense"
    assert usd.scalars(select(BudgetAmount)).one().amount == "0"
    categories.update_category(usd, 2, CategoryUpdateIn(group_id=2))
    categories.update_category_group(usd, 3, CategoryGroupUpdateIn(kind="income"))
    budgets.delete_override(usd, "2099-01", 1, reason="Remove")
    categories.update_category(usd, 1, CategoryUpdateIn(group_id=2))


def test_cash_flow_inclusion_splits_and_archives(usd: Session) -> None:
    budgets.set_targets(usd, MONTH, {1: _baseline("30"), 5: _once("7")}, reason="Plan")
    with ledger_commit(usd, actor="test", reason="Transactions"):
        parent = _tx(usd, "-20", None, is_split_parent=True)
        usd.flush()
        _tx(usd, "-8", 1, parent_transaction_id=parent.id)
        _tx(usd, "-12", None, parent_transaction_id=parent.id)
        _tx(usd, "14", 1, status="pending")
        _tx(usd, "90", 3)
        _tx(usd, "-4", 3)
        _tx(usd, "4", None)
        _tx(usd, "-45", None, account=2)
        _tx(usd, "-30", None, is_transfer=True)
        _tx(usd, "-9", 4, deleted_at=NOW)
        _tx(usd, "-90", 4, day="2028-01-31")
        _tx(usd, "-90", 4, day="2028-03-01")

    categories.update_category(usd, 1, CategoryUpdateIn(status="archived"))
    categories.update_category(usd, 4, CategoryUpdateIn(status="archived"))
    categories.update_category_group(usd, 4, CategoryGroupUpdateIn(status="archived"))
    assert all(setting.included for setting in budgets.list_account_settings(usd))
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "51"
    exclude = BudgetAccountSettingIn(included=False)
    budgets.set_account_inclusion(usd, 2, exclude)
    head = system.list_ledger_commits(usd)[0]
    assert head.patches[0].table_name == "budget_excluded_account"
    budgets.set_account_inclusion(usd, 2, exclude)
    assert system.list_ledger_commits(usd)[0] == head
    report = budget_report.get_monthly_budget(usd, MONTH)
    assert [row.category_id for row in report.categories] == [2, 1, 5]
    assert report.categories[0].spent == report.categories[0].planned == "0"
    assert report.categories[1].spent == "-6"
    assert report.categories[1].remaining == "36"
    assert report.summary.model_dump() == {
        "planned_expense": "37",
        "actual_expense": "6",
        "remaining_expense": "31",
        "actual_income_categorized": "86",
        "uncategorized_outflow": "12",
        "uncategorized_inflow": "4",
        "actual_income": "90",
        "actual_net_cash_flow": "84",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
    }
    budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=True))
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "51"


def test_account_inclusion_and_history_survive_archive_and_reactivation(
    usd: Session,
) -> None:
    with ledger_commit(usd, actor="test", reason="History before archiving"):
        _tx(usd, "-15", 1, account=1)
        _tx(usd, "-3", 2, account=2)
    budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=False))
    for account in (1, 2):
        accounts.update_account(usd, account, AccountUpdateIn(status="archived"))
    assert budgets.list_account_settings(usd) == []
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "15"
    with pytest.raises(ConflictError):
        budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=True))
    for account in (1, 2):
        accounts.update_account(usd, account, AccountUpdateIn(status="active"))
    settings = budgets.list_account_settings(usd)
    assert {row.account_id: row.included for row in settings} == {1: True, 2: False}
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "15"
    budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=True))
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "18"


def test_archived_rows_use_valued_plans_and_count_activity_before_netting(
    usd: Session,
) -> None:
    budgets.set_targets(
        usd,
        MONTH,
        {
            1: _baseline("12", 2),
            2: _baseline("0.000000000000000001", 3),
            4: _baseline("7", 4),
        },
        reason="Foreign asset targets",
    )
    _rate(usd, 2, 1, "0", NOW)
    _rate(usd, 3, 1, "0.4", NOW)
    with ledger_commit(usd, actor="test", reason="Refund"):
        _tx(usd, "-9", 5)
        _tx(usd, "9", 5)
    categories.update_category_group(usd, 1, CategoryGroupUpdateIn(status="archived"))
    categories.update_category(usd, 4, CategoryUpdateIn(status="archived"))
    categories.update_category(usd, 5, CategoryUpdateIn(status="archived"))

    report = budget_report.get_monthly_budget(usd, MONTH)
    rows = {row.category_id: row for row in report.categories}
    assert set(rows) == {4, 5}
    assert rows[4].target_amount == "7" and rows[4].missing_rate_asset_ids == [4]
    assert rows[5].spent == rows[5].planned == "0"
    assert report.summary.missing_rate_asset_ids == [4]
    assert not report.summary.is_valuation_complete
    assert report.summary.planned_expense == report.summary.actual_expense == "0"


def test_direct_then_two_hops_at_each_cutoff(usd: Session) -> None:
    _rate(usd, 3, 1, "2", "2000-01-01T00:00:00Z")
    _rate(usd, 1, 2, "3", "2000-01-01T00:00:00Z")
    _rate(usd, 1, 2, "4", "2028-02-03T00:00:00Z")
    _rate(usd, 3, 2, "11", "2028-02-04T23:59:59Z")
    _rate(usd, 3, 2, "12", "2028-02-04T23:59:59Z")
    _rate(usd, 3, 2, "10.25", "2028-02-29T23:59:59Z")
    _rate(usd, 3, 2, "100", "2028-03-01T00:00:00Z")
    budgets.set_targets(usd, MONTH, {1: _baseline("2", 3)}, reason="Plan")
    with ledger_commit(usd, actor="test", reason="Daily"):
        for day in ("01", "03", "04"):
            _tx(usd, "-1", 1, day=f"2028-02-{day}", asset=3)
        _tx(usd, "1", 3, day="2028-02-29", asset=3)
        _tx(usd, "1", None, day="2028-02-29", asset=2)
    result = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=2)
    row = next(row for row in result.categories if row.category_id == 1)
    assert row.target_asset_id == 3 and row.target_amount == "2"
    assert row.planned == "20.5"
    assert row.spent == "26"
    assert row.remaining == "-5.5"
    assert result.summary.is_valuation_complete
    assert result.summary.actual_net_cash_flow == "-14.75"


def test_missing_rates_and_zero_rates(usd: Session) -> None:
    budgets.set_targets(usd, MONTH, {2: _baseline("10", 4)}, reason="Plan")
    _rate(usd, 1, 4, "10", "2028-02-01T00:00:00Z")
    _rate(usd, 5, 1, "0", "2028-02-01T00:00:00Z")
    with ledger_commit(usd, actor="test", reason="Missing prices"):
        _tx(usd, "-100", 2, asset=4)
        _tx(usd, "40", 2, asset=3)
        _tx(usd, "10", 3, asset=2)
        _tx(usd, "-3", None, asset=3)
        _tx(usd, "-100", 1, asset=5)
        _tx(usd, "-12", 2)
    result = budget_report.get_monthly_budget(usd, MONTH)
    assert not result.summary.is_valuation_complete
    assert result.summary.missing_rate_asset_ids == [2, 3, 4]
    assert result.summary.actual_net_cash_flow == "-12"
    zero = next(row for row in result.categories if row.category_id == 1)
    assert zero.is_valuation_complete and zero.spent == "0"
    partial = next(row for row in result.categories if row.category_id == 2)
    assert partial.missing_rate_asset_ids == [3, 4]
    assert partial.spent == "12" and partial.remaining == "-12"
    assert not partial.is_valuation_complete
    assert partial.planned == "0" and partial.target_amount == "10"


def test_summary_adds_rounded_category_subtotals(usd: Session) -> None:
    tiny = "0.000000000000000001"
    _rate(usd, 2, 1, "0.5", NOW)
    with ledger_commit(usd, actor="test", reason="Two half units"):
        _tx(usd, f"-{tiny}", 1, asset=2)
        _tx(usd, f"-{tiny}", 2, asset=2)
    report = budget_report.get_monthly_budget(usd, MONTH)
    assert {row.category_id: row.spent for row in report.categories} == {
        1: tiny,
        2: tiny,
        4: "0",
        5: "0",
    }
    assert report.summary.actual_expense == "0.000000000000000002"
    assert report.summary.remaining_expense == "-0.000000000000000002"
    assert report.summary.actual_net_cash_flow == "-0.000000000000000002"


def test_exact_accumulation_then_round_half_up(usd: Session) -> None:
    tiny = "0.000000000000000001"
    huge = "9" * 38
    budgets.set_targets(
        usd,
        MONTH,
        {1: _baseline(huge), 2: _baseline(huge), 4: _baseline(tiny, 2)},
        reason="Unrounded plans",
    )
    _rate(usd, 2, 1, "0.5", "2028-02-01T00:00:00Z")
    with ledger_commit(usd, actor="test", reason="Tiny and large amounts"):
        _tx(usd, f"-{huge}", 1)
        _tx(usd, f"-{tiny}", 1)
        _tx(usd, huge, 1)
        _tx(usd, tiny, 4, asset=2)
        _tx(usd, tiny, 3, asset=2)
        _tx(usd, tiny, 3, asset=2)
    with localcontext(prec=4):
        result = budget_report.get_monthly_budget(usd, MONTH)
    one = next(row for row in result.categories if row.category_id == 1)
    four = next(row for row in result.categories if row.category_id == 4)
    assert one.spent == tiny
    assert one.remaining == str(int(huge) - 1) + "." + "9" * 18
    assert four.spent == f"-{tiny}" and four.planned == tiny
    assert result.summary.actual_income == tiny
    assert result.summary.actual_expense == "0"
    assert result.summary.actual_net_cash_flow == tiny
    assert result.summary.planned_expense == str(int(huge) * 2) + tiny[1:]


def test_report_uses_one_snapshot_and_preserves_outer_transactions(
    usd: Session,
) -> None:
    engine = usd.get_bind()
    inserted = False

    def create_category_between_reads(
        conn: object, cursor: object, sql: str, *args: object
    ) -> None:
        nonlocal inserted
        if inserted or 'FROM "transaction"' not in sql:
            return
        inserted = True
        with (
            Session(engine) as writer,
            ledger_commit(writer, actor="test", reason="Concurrent"),
        ):
            writer.add(Category(id=6, group_id=1, name="Utilities", **STAMPS))
            writer.flush()
            _tx(writer, "-123", 6)

    event.listen(engine, "before_cursor_execute", create_category_between_reads)
    try:
        first = budget_report.get_monthly_budget(usd, MONTH)
    finally:
        event.remove(engine, "before_cursor_execute", create_category_between_reads)

    assert inserted
    assert first.summary.actual_income == first.summary.actual_expense == "0"
    assert all(row.category_id != 6 for row in first.categories)
    with ledger_commit(usd, actor="test", reason="Already writing"):
        _tx(usd, "-1", 6)
        usd.flush()
        second = budget_report.get_monthly_budget(usd, MONTH)
        assert second.summary.actual_expense == "124"
        assert second.summary.actual_income == "0"
        _tx(usd, "-2", 6)
    assert budget_report.get_monthly_budget(usd, MONTH).summary.actual_expense == "126"


def test_mutations_hold_writer_lock_through_validation_only_as_needed(
    usd: Session,
) -> None:
    engine = usd.get_bind()
    with engine.connect() as conn:
        db_path = conn.exec_driver_sql("PRAGMA database_list").first()[2]
    contender = sqlite3.connect(db_path, timeout=0)
    checks = 0

    def check_writer_lock(
        conn: object, cursor: object, sql: str, *args: object
    ) -> None:
        nonlocal checks
        if sql.startswith("SELECT") and "FROM category " in sql:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                contender.execute("BEGIN IMMEDIATE")
            checks += 1

    def check_released() -> None:
        contender.execute("BEGIN IMMEDIATE")
        contender.rollback()

    event.listen(engine, "before_cursor_execute", check_writer_lock)
    try:
        budgets.set_targets(usd, MONTH, {1: _baseline("5")}, reason="Create")
        check_released()
        pending = Account(name="Not saved", **STAMPS)
        usd.add(pending)
        budgets.set_targets(usd, MONTH, {1: _baseline("5")}, reason="No-op")
        check_released()
        with pytest.raises(ConflictError):
            categories.update_category(usd, 1, CategoryUpdateIn(group_id=2))
        check_released()
        assert checks >= 3
        assert pending in usd.new
    finally:
        event.remove(engine, "before_cursor_execute", check_writer_lock)
        contender.close()
