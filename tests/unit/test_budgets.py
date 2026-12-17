"""Monthly budget targets, archiving, ledger history, netting and valuation."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import localcontext
from pathlib import Path

import pytest
from app.db import Base, build_engine, build_session_factory
from app.ledger import install_ledger_triggers, ledger_commit
from app.models import (
    Account,
    Asset,
    BudgetAmount,
    BudgetExcludedAccount,
    Category,
    CategoryGroup,
    LedgerPatch,
    Transaction,
)
from app.schemas import (
    AccountUpdateIn,
    AssetRateCreateIn,
    BudgetAccountSettingIn,
    BudgetCategoryOut,
    BudgetTargetFields,
    BudgetTargetIn,
    BudgetTargetsIn,
    CategoryCreateIn,
    CategoryGroupUpdateIn,
    CategoryUpdateIn,
    MonthlyBudgetOut,
)
from app.services import (
    accounts,
    asset_rates,
    budget_report,
    budget_targets,
    budgets,
    categories,
    funds,
    system,
)
from app.services.errors import ConflictError, DomainValidationError, NotFoundError
from pydantic import ValidationError
from sqlalchemy import event, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

MONTH = "2028-02"
NOW = "2028-02-01T12:00:00Z"
STAMPS = {"created_at": NOW, "updated_at": NOW}
USD, EUR, ETH, CAD, JPY, UNKNOWN = range(1, 7)
RENT, FOOD, PAY, FUEL, FLIGHTS = range(1, 6)
TINY = "0.000000000000000001"
ARCHIVE = CategoryUpdateIn(status="archived")
ARCHIVE_GROUP = CategoryGroupUpdateIn(status="archived")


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
                session.add(Asset(id=UNKNOWN, name="?", is_unknown=True, **STAMPS))
                session.add_all(
                    [
                        Account(id=1, name="Cash", **STAMPS),
                        Account(id=2, name="Card", **STAMPS),
                        CategoryGroup(id=1, name="Home", **STAMPS),
                        CategoryGroup(id=2, name="Work", **STAMPS),
                        CategoryGroup(id=3, name="auto", **STAMPS),
                        CategoryGroup(id=4, name="Travel", **STAMPS),
                    ]
                )
                session.flush()
                for i, group, name in [
                    (RENT, 1, "Rent"),
                    (FOOD, 1, "food"),
                    (PAY, 2, "Pay"),
                    (FUEL, 3, "Fuel"),
                    (FLIGHTS, 4, "Flights"),
                ]:
                    session.add(Category(id=i, group_id=group, name=name, **STAMPS))
            yield session
    finally:
        engine.dispose()


@pytest.fixture()
def usd(db: Session) -> Session:
    system.upsert_setting(db, key="base_asset_id", value=str(USD))
    return db


@pytest.fixture()
def february(usd: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    """A session whose category edits happen in MONTH."""
    monkeypatch.setattr(categories, "utc_now_iso", lambda: "2028-02-29T23:59:59Z")
    return usd


def test_budget_schema_indexes_foreign_keys_and_checks(db: Session) -> None:
    insp = inspect(db.get_bind())
    assert {
        (fk["name"], fk["referred_table"])
        for fk in insp.get_foreign_keys("budget_amount")
    } == {
        ("fk_budget_amount_category_id", "category"),
        ("fk_budget_amount_asset_id", "asset"),
    }
    assert [
        (fk["name"], fk["referred_table"])
        for fk in insp.get_foreign_keys("budget_excluded_account")
    ] == [("fk_budget_excluded_account_account_id", "account")]
    assert {
        (index["name"], tuple(index["column_names"]), bool(index["unique"]))
        for index in insp.get_indexes("budget_amount")
    } == {
        ("ix_budget_amount_cat_month", ("category_id", "month"), False),
        ("ix_budget_amount_asset_id", ("asset_id",), False),
    }
    assert [
        (unique["name"], unique["column_names"])
        for unique in insp.get_unique_constraints("budget_amount")
    ] == [("uq_budget_amount_cat_month_applies", ["category_id", "month", "applies"])]
    assert {check["name"] for check in insp.get_check_constraints("budget_amount")} == {
        "ck_budget_amount_month_fmt",
        "ck_budget_amount_applies",
        "ck_budget_amount_asset_with_amount",
    }


def test_budget_tables_enforce_the_ledger_and_their_constraints(db: Session) -> None:
    target = {
        "category_id": FOOD,
        "month": MONTH,
        "applies": "onward",
        "amount": "123.4",
        **STAMPS,
    }
    for row in (
        BudgetExcludedAccount(account_id=1, created_at=NOW),
        BudgetAmount(asset_id=USD, **target),
    ):
        db.add(row)
        with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
            db.flush()
        db.rollback()

    with ledger_commit(db, actor="test", reason="Budget rows") as commit_id:
        db.add(BudgetAmount(asset_id=USD, **target))
        db.add(BudgetExcludedAccount(account_id=1, created_at=NOW))
    patches = db.scalars(select(LedgerPatch).where(LedgerPatch.commit_id == commit_id))
    assert {p.table_name: json.loads(p.after_json or "") for p in patches} == {
        "budget_amount": {"id": 1, "asset_id": USD, **target},
        "budget_excluded_account": {"account_id": 1, "created_at": NOW},
    }

    for changes, expected_error in (
        ({}, "UNIQUE"),
        ({"month": "2026-1"}, "ck_budget_amount_month_fmt"),
        ({"applies": "past"}, "ck_budget_amount_applies"),
        ({"applies": "this_month", "amount": None}, "asset_with_amount"),
        ({"applies": "this_month", "asset_id": None}, "asset_with_amount"),
        ({"applies": "this_month", "category_id": 999}, "FOREIGN KEY"),
        ({"applies": "this_month", "asset_id": 999}, "FOREIGN KEY"),
    ):
        with (
            pytest.raises(IntegrityError, match=expected_error),
            ledger_commit(db, actor="test", reason="Rejected row"),
        ):
            db.add(BudgetAmount(**(target | {"asset_id": EUR} | changes)))

    # Null in both columns is a valid row: the category is not budgeted.
    with ledger_commit(db, actor="test", reason="Not budgeted"):
        db.add(
            BudgetAmount(
                **(target | {"month": "2028-03", "amount": None}), asset_id=None
            )
        )


def _onward(
    amount: str | None, asset_id: int | None = None, *, clear: bool = False
) -> BudgetTargetFields:
    return BudgetTargetFields(
        applies="onward", amount=amount, asset_id=asset_id, clear_future=clear
    )


def _once(amount: str | None, asset_id: int | None = None) -> BudgetTargetFields:
    return BudgetTargetFields(applies="this_month", amount=amount, asset_id=asset_id)


def _set(db: Session, month: str, category: int, target: BudgetTargetFields) -> None:
    budgets.set_targets(db, month, {category: target}, reason="Set")


def _tx(
    db: Session,
    amount: str,
    category: int | None,
    *,
    day: str = "2028-02-01",
    asset: int = USD,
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


def _rate(db: Session, asset_id: int, quote: int, value: str, at: str = NOW) -> None:
    asset_rates.create_asset_rate(
        db, asset_id, AssetRateCreateIn(quote_asset_id=quote, rate=value, as_of=at)
    )


def _head(db: Session) -> int | None:
    return system.get_health(db, version="test").head_commit_id


def _stored(db: Session, category: int) -> list[tuple[str, str, str | None]]:
    return [
        tuple(row)
        for row in db.execute(
            select(BudgetAmount.month, BudgetAmount.applies, BudgetAmount.amount)
            .where(BudgetAmount.category_id == category)
            .order_by(BudgetAmount.month, BudgetAmount.applies)
        )
    ]


def _resolved(
    db: Session, month: str, category: int = RENT
) -> tuple[str | None, str, str | None]:
    target = budget_targets.resolve_targets(db, month, [category])[category]
    assert (target.target_amount is None) == (target.target_asset_id is None)
    return target.target_amount, target.target_source, target.baseline_effective_from


def _row(report: MonthlyBudgetOut, category: int) -> BudgetCategoryOut:
    return next(row for row in report.categories if row.category_id == category)


def _amounts(report: MonthlyBudgetOut, category: int) -> tuple[str, str, str]:
    row = _row(report, category)
    return row.planned, row.actual, row.difference


@contextmanager
def _during_next_write(db: Session, action: Callable[[Session], object]) -> Iterator:
    """Let another session commit between a write's first check and its ledger commit."""
    engine = db.get_bind()
    pending = [action]

    def interleave(conn: object, cursor: object, sql: str, *args: object) -> None:
        if pending and sql.startswith("INSERT INTO ledger_commit"):
            with build_session_factory(engine)() as other:
                pending.pop()(other)

    event.listen(engine, "before_cursor_execute", interleave)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", interleave)
    assert not pending


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------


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
    "amount", [1, -5.5, False, "", "1e-19", "9" * 39, "Inf", "1_000", "NaN"]
)
def test_invalid_amount(amount: object) -> None:
    with pytest.raises(ValidationError):
        BudgetTargetIn.model_validate({"amount": amount, "applies": "onward"})


def test_request_bodies() -> None:
    def parse(**fields: object) -> BudgetTargetIn:
        return BudgetTargetIn.model_validate({"applies": "onward", **fields})

    assert parse(amount=" -0500.000 ").amount == "-500"
    assert parse(amount="+5e3").amount == "5000"
    assert parse(amount="-0").amount == "0"
    assert parse(amount=None).amount is None
    assert parse(amount=None, asset_id=None).asset_id is None
    assert parse(amount="1", asset_id=None).asset_id is None
    default = parse(amount="1")
    assert default.reason == "Set budget target" and default.clear_future is False
    assert default.asset_id is None

    for invalid in [
        {},
        {"amount": None, "asset_id": 1},
        {"amount": "1", "applies": "this_month", "clear_future": True},
        {"amount": "1", "applies": "forever"},
        {"amount": "1", "asset_id": True},
        {"amount": "1", "clear_future": 1},
        {"amount": "1", "clear_future": None},
        {"amount": "1", "reason": None},
        {"amount": "1", "reason": " "},
        {"amount": "1", "reason": "x" * 201},
        {"amount": "1", "income": "20"},
    ]:
        with pytest.raises(ValidationError):
            parse(**invalid)

    entry = {"category_id": 1, "amount": "1", "applies": "onward"}
    many = BudgetTargetsIn.model_validate({"targets": [entry]})
    assert many.reason == "Set budget targets"
    for targets in ([], [entry, entry], [entry | {"category_id": False}]):
        with pytest.raises(ValidationError):
            BudgetTargetsIn.model_validate({"targets": targets})

    setting = BudgetAccountSettingIn.model_validate({"included": True})
    assert setting.reason == "Update budget account inclusion"
    for body in ({"included": 0}, {"included": True, "reason": None}, {}):
        with pytest.raises(ValidationError):
            BudgetAccountSettingIn.model_validate(body)


# ---------------------------------------------------------------------------
# Target resolution and writes
# ---------------------------------------------------------------------------


def test_resolution_prefers_override_then_latest_baseline(usd: Session) -> None:
    _set(usd, "2028-01", RENT, _onward("-500"))
    _set(usd, "2028-03", RENT, _once("-900", EUR))
    _set(usd, "2028-04", RENT, _onward("0"))
    _set(usd, "2028-05", RENT, _once(None))
    _set(usd, "2028-06", RENT, _onward(None))
    _set(usd, "2028-07", RENT, _once("20"))

    assert {m: _resolved(usd, f"2028-{m:02d}") for m in range(1, 9)} == {
        1: ("-500", "onward", "2028-01"),
        2: ("-500", "onward", "2028-01"),
        3: ("-900", "this_month", "2028-01"),
        4: ("0", "onward", "2028-04"),
        5: (None, "this_month", "2028-04"),
        6: (None, "onward", "2028-06"),
        7: ("20", "this_month", "2028-06"),
        8: (None, "onward", "2028-06"),
    }
    assert _resolved(usd, "2027-12") == (None, "none", None)
    assert _resolved(usd, "2028-07", FOOD) == (None, "none", None)


def test_bulk_write_order_history_and_clear_future(usd: Session) -> None:
    initial = budgets.set_targets(
        usd, MONTH, {FOOD: _once("-100"), RENT: _onward("-.5e2")}, reason="First"
    )
    assert [row.category_id for row in initial] == [FOOD, RENT]
    assert initial[0].baseline_effective_from is None
    assert initial[1].target_amount == "-50" and initial[1].target_asset_id == USD
    first = system.list_ledger_commits(usd)[0]
    assert first.reason == "First" and first.patch_count == 2
    _set(usd, MONTH, RENT, _onward("-50.0"))
    assert _head(usd) == first.id

    budgets.set_targets(
        usd, "2028-03", {RENT: _onward("-50"), FOOD: _onward("-42")}, reason="Later"
    )
    _set(usd, "2028-03", RENT, _once("-12000"))

    # Writing another asset replaces the row, and later rows stay.
    _set(usd, MONTH, RENT, _onward("-70", EUR))
    assert [p.op for p in system.list_ledger_commits(usd)[0].patches] == ["update"]
    assert _resolved(usd, "2028-03") == ("-12000", "this_month", "2028-03")
    assert _resolved(usd, "2028-04") == ("-50", "onward", "2028-03")

    # An onward write replaces this month's override; clear_future also drops later rows.
    _set(usd, MONTH, RENT, _once("-22"))
    _set(usd, MONTH, RENT, _onward("-70", EUR, clear=True))
    reset = system.list_ledger_commits(usd)[0]
    assert [patch.op for patch in reset.patches] == ["delete"] * 3
    assert _stored(usd, RENT) == [(MONTH, "onward", "-70")]
    assert _resolved(usd, "2028-04", FOOD)[0] == "-42"
    _set(usd, MONTH, RENT, _onward("-70", EUR, clear=True))
    assert _head(usd) == reset.id


def test_not_budgeted_is_saved_like_any_target_and_differs_from_zero(
    db: Session,
) -> None:
    # Null needs no base asset; zero does.
    [saved] = budgets.set_targets(db, MONTH, {RENT: _onward(None)}, reason="Never")
    assert (saved.target_amount, saved.target_asset_id) == (None, None)
    assert saved.target_source == "onward" and saved.baseline_effective_from == MONTH
    head = _head(db)
    _set(db, MONTH, RENT, _onward(None))
    assert _head(db) == head
    with pytest.raises(DomainValidationError, match="base_asset_id"):
        _set(db, MONTH, RENT, _onward("0"))
    assert _head(db) == head

    _set(db, MONTH, RENT, _onward("0", EUR))
    assert _resolved(db, MONTH) == ("0", "onward", MONTH)
    _set(db, MONTH, RENT, _onward(None))
    row = db.scalars(select(BudgetAmount)).one()
    assert (row.amount, row.asset_id) == (None, None)


def test_override_reversion(usd: Session) -> None:
    _set(usd, MONTH, RENT, _onward("-50"))
    budgets.set_targets(
        usd, MONTH, {RENT: _once("0"), FOOD: _once("-8")}, reason="Overrides"
    )
    for category in (RENT, FOOD):
        budgets.delete_override(usd, MONTH, category, reason="Revert")
    head = _head(usd)
    for category in (RENT, 404, 2**64):
        budgets.delete_override(usd, MONTH, category, reason="Repeat")
    for reason in (" ", "x" * 201):
        with pytest.raises(DomainValidationError):
            budgets.delete_override(usd, MONTH, RENT, reason=reason)
    assert _head(usd) == head
    assert _resolved(usd, MONTH) == ("-50", "onward", MONTH)
    assert _resolved(usd, MONTH, FOOD) == (None, "none", None)


def test_an_archived_categorys_override_can_be_reverted(february: Session) -> None:
    _set(february, "2028-01", RENT, _onward("-50"))
    _set(february, "2028-01", RENT, _once("-90"))
    categories.update_category(february, RENT, ARCHIVE)
    budgets.delete_override(february, "2028-01", RENT, reason=f" {'x' * 200} ")
    assert _resolved(february, "2028-01") == ("-50", "onward", "2028-01")
    assert system.list_ledger_commits(february)[0].reason == "x" * 200


def test_invalid_entry_leaves_all_targets_and_history_intact(usd: Session) -> None:
    categories.update_category(usd, FUEL, ARCHIVE)
    _set(usd, "2028-03", RENT, _onward("-200"))
    before = _head(usd)
    for key, item, error in [
        (FOOD, _onward("-20", 999), NotFoundError),
        (FOOD, _onward("-20", 2**64), NotFoundError),
        (FOOD, _onward("-20", UNKNOWN), DomainValidationError),
        (FUEL, _once("-20"), ConflictError),
        (FUEL, _once(None), ConflictError),
        (404, _once("-20"), NotFoundError),
        (2**64, _once("-20"), NotFoundError),
    ]:
        with pytest.raises(error):
            budgets.set_targets(
                usd, MONTH, {RENT: _onward("-11", clear=True), key: item}, reason="Bulk"
            )
        assert _head(usd) == before
        assert usd.scalars(select(BudgetAmount)).one().amount == "-200"


def test_moving_a_category_keeps_its_targets(usd: Session) -> None:
    _set(usd, MONTH, RENT, _onward("-500"))
    moved = categories.update_category(usd, RENT, CategoryUpdateIn(group_id=2))
    assert moved.group_name == "Work"
    assert _stored(usd, RENT) == [(MONTH, "onward", "-500")]
    categories.update_category(usd, FLIGHTS, ARCHIVE)
    categories.update_category_group(usd, 4, ARCHIVE_GROUP)
    with pytest.raises(ConflictError):
        categories.update_category(usd, RENT, CategoryUpdateIn(group_id=4))


# ---------------------------------------------------------------------------
# Archiving
# ---------------------------------------------------------------------------

type Rows = list[tuple[str, str, str | None]]


@pytest.mark.parametrize(
    ("rows", "idle", "in_use"),
    [
        pytest.param(
            [("2028-01", "onward", "-5")],
            [("2028-01", "onward", "-5"), ("2028-02", "onward", None)],
            [("2028-01", "onward", "-5"), ("2028-03", "onward", None)],
            id="earlier baseline is ended",
        ),
        pytest.param(
            [
                ("2028-01", "onward", "0"),
                ("2028-01", "this_month", "-9"),
                ("2028-02", "onward", "-6"),
                ("2028-02", "this_month", "-7"),
                ("2028-03", "onward", "-8"),
                ("2028-05", "this_month", "4"),
            ],
            [
                ("2028-01", "onward", "0"),
                ("2028-01", "this_month", "-9"),
                ("2028-02", "onward", None),
            ],
            [
                ("2028-01", "onward", "0"),
                ("2028-01", "this_month", "-9"),
                ("2028-02", "onward", "-6"),
                ("2028-02", "this_month", "-7"),
                ("2028-03", "onward", None),
            ],
            id="rows from the stop month on are replaced",
        ),
        pytest.param(
            [("2028-01", "this_month", "-5"), ("2028-04", "onward", "-5")],
            [("2028-01", "this_month", "-5")],
            [("2028-01", "this_month", "-5")],
            id="no baseline to end",
        ),
        pytest.param(
            [("2028-01", "onward", None), ("2028-03", "this_month", "-5")],
            [("2028-01", "onward", None)],
            [("2028-01", "onward", None)],
            id="baseline already not budgeted",
        ),
        pytest.param(
            [("2027-01", "onward", "-5"), ("2028-02", "onward", None)],
            None,
            None,
            id="already stopped",
        ),
        pytest.param([("2027-01", "onward", None)], None, None, id="never budgeted"),
        pytest.param([], None, None, id="no targets"),
    ],
)
@pytest.mark.parametrize("has_activity", [False, True])
def test_archiving_stops_targets_from_the_stop_month(
    february: Session,
    rows: Rows,
    idle: Rows | None,
    in_use: Rows | None,
    has_activity: bool,
) -> None:
    for month, applies, amount in rows:
        _set(
            february,
            month,
            RENT,
            BudgetTargetFields.model_validate({"applies": applies, "amount": amount}),
        )
    stored = _stored(february, RENT)
    assert stored == rows
    _set(february, "2028-01", FOOD, _onward("-1"))
    if has_activity:
        with ledger_commit(february, actor="test", reason="Activity"):
            _tx(february, "-1", RENT, day="2028-02-29")

    categories.update_category(february, RENT, ARCHIVE)

    expected = in_use if has_activity else idle
    assert _stored(february, RENT) == (rows if expected is None else expected)
    commit = system.list_ledger_commits(february)[0]
    tables = {patch.table_name for patch in commit.patches}
    assert tables == {"category"} | ({"budget_amount"} if expected else set())
    assert _stored(february, FOOD) == [("2028-01", "onward", "-1")]
    stop = "2028-03" if has_activity else "2028-02"
    for month in (stop, "2028-05", "2029-01"):
        assert _resolved(february, month)[0] is None

    # Unarchiving restores nothing until a new target is set.
    after = _stored(february, RENT)
    categories.update_category(february, RENT, CategoryUpdateIn(status="active"))
    assert _stored(february, RENT) == after
    _set(february, stop, RENT, _onward("-3"))
    assert _resolved(february, "2028-06")[0] == "-3"


def test_only_counted_transactions_in_the_current_month_delay_the_stop(
    february: Session,
) -> None:
    _set(february, "2028-01", RENT, _onward("-5"))
    with ledger_commit(february, actor="test", reason="Not counted"):
        _tx(february, "-1", RENT, day="2028-01-31")
        _tx(february, "-1", RENT, day="2028-03-01")
        _tx(february, "-1", RENT, deleted_at=NOW)
        _tx(february, "-1", RENT, account=2)
        _tx(february, "-1", FOOD)
    excluded = BudgetAccountSettingIn(included=False)
    budgets.set_account_inclusion(february, 2, excluded)
    categories.update_category(february, RENT, ARCHIVE)
    assert _stored(february, RENT)[-1] == (MONTH, "onward", None)


def test_archiving_in_december_stops_in_january(
    usd: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(categories, "utc_now_iso", lambda: "2028-12-31T23:59:59Z")
    _set(usd, MONTH, RENT, _onward("-5"))
    with ledger_commit(usd, actor="test", reason="Activity"):
        _tx(usd, "-1", RENT, day="2028-12-01")
    categories.update_category(usd, RENT, ARCHIVE)
    assert _stored(usd, RENT)[-1] == ("2029-01", "onward", None)


def test_a_group_with_an_active_category_cannot_be_archived(february: Session) -> None:
    _set(february, MONTH, RENT, _onward("-5"))
    categories.update_category(february, FOOD, ARCHIVE)
    before = _head(february)
    with pytest.raises(ConflictError, match="active categories"):
        categories.update_category_group(
            february, 1, CategoryGroupUpdateIn(name="Old", status="archived")
        )
    assert _head(february) == before
    group = categories.get_category_group(february, 1)
    assert (group.name, group.status, group.archived_at) == ("Home", "active", None)
    assert _stored(february, RENT) == [(MONTH, "onward", "-5")]


def test_archiving_a_group_never_changes_a_budget(february: Session) -> None:
    _set(february, MONTH, RENT, _onward("-5"))
    with ledger_commit(february, actor="test", reason="Activity"):
        tx = _tx(february, "-1", RENT)
    for category in (RENT, FOOD):
        categories.update_category(february, category, ARCHIVE)
    stored = _stored(february, RENT)
    assert stored == [(MONTH, "onward", "-5"), ("2028-03", "onward", None)]

    # The stop month was set when the category was archived, even if its activity goes away.
    with ledger_commit(february, actor="test", reason="Delete activity"):
        tx.deleted_at = NOW
    categories.update_category_group(february, 1, ARCHIVE_GROUP)
    commit = system.list_ledger_commits(february)[0]
    assert [patch.table_name for patch in commit.patches] == ["category_group"]
    assert _stored(february, RENT) == stored

    categories.update_category_group(february, 1, ARCHIVE_GROUP)
    assert _head(february) == commit.id


# ---------------------------------------------------------------------------
# Writes that race with another session
# ---------------------------------------------------------------------------


def test_target_write_rejects_a_category_archived_meanwhile(february: Session) -> None:
    with (
        _during_next_write(
            february, lambda other: categories.update_category(other, RENT, ARCHIVE)
        ),
        pytest.raises(ConflictError),
    ):
        _set(february, MONTH, RENT, _onward("-5"))
    assert _stored(february, RENT) == []
    assert system.list_ledger_commits(february)[0].reason == "Update category"


def test_archiving_clears_targets_set_meanwhile(february: Session) -> None:
    with _during_next_write(
        february, lambda other: _set(other, "2028-04", RENT, _onward("-5"))
    ):
        categories.update_category(february, RENT, ARCHIVE)
    assert _stored(february, RENT) == []


@pytest.mark.parametrize("group_archived_first", [True, False])
@pytest.mark.parametrize(
    "add_active_category",
    [
        pytest.param(
            lambda db: categories.create_category(
                db, CategoryCreateIn(group_id=4, name="Hotels")
            ),
            id="created",
        ),
        pytest.param(
            lambda db: categories.update_category(
                db, RENT, CategoryUpdateIn(group_id=4)
            ),
            id="moved in",
        ),
        pytest.param(
            lambda db: categories.update_category(
                db, FLIGHTS, CategoryUpdateIn(status="active")
            ),
            id="reactivated",
        ),
    ],
)
def test_an_archived_group_never_gains_an_active_category_meanwhile(
    february: Session,
    add_active_category: Callable[[Session], object],
    group_archived_first: bool,
) -> None:
    def archive_group(db: Session) -> None:
        categories.update_category_group(db, 4, ARCHIVE_GROUP)

    categories.update_category(february, FLIGHTS, ARCHIVE)
    first, second = add_active_category, archive_group
    if group_archived_first:
        first, second = second, first
    with _during_next_write(february, first), pytest.raises(ConflictError):
        second(february)

    group = categories.get_category_group(february, 4)
    active = [c.id for c in group.categories if c.status == "active"]
    assert group.status == ("archived" if group_archived_first else "active")
    assert len(active) == (0 if group_archived_first else 1)


def test_group_rename_rejects_a_name_taken_meanwhile(february: Session) -> None:
    rename = CategoryGroupUpdateIn(name="Bills")
    with (
        _during_next_write(
            february, lambda other: categories.update_category_group(other, 3, rename)
        ),
        pytest.raises(ConflictError),
    ):
        categories.update_category_group(february, 1, rename)


def test_target_write_uses_the_base_asset_and_rows_stored_meanwhile(
    usd: Session,
) -> None:
    def change(other: Session) -> None:
        system.upsert_setting(other, key="base_asset_id", value=str(EUR))
        _set(other, MONTH, RENT, _onward("-1"))

    with _during_next_write(usd, change):
        _set(usd, MONTH, RENT, _onward("-5"))
    row = usd.scalars(select(BudgetAmount)).one()
    assert (row.amount, row.asset_id) == ("-5", EUR)


def test_account_setting_rejects_an_account_archived_meanwhile(usd: Session) -> None:
    archive = AccountUpdateIn(status="archived")
    with (
        _during_next_write(
            usd, lambda other: accounts.update_account(other, 2, archive)
        ),
        pytest.raises(ConflictError),
    ):
        budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=False))


# ---------------------------------------------------------------------------
# Report: rows, netting and totals
# ---------------------------------------------------------------------------


def test_paycheck_groceries_and_a_returned_purchase(usd: Session) -> None:
    budgets.set_targets(
        usd, MONTH, {FOOD: _onward("-500"), FUEL: _onward("-200")}, reason="Plan"
    )
    with ledger_commit(usd, actor="test", reason="Month"):
        _tx(usd, "5000", PAY)
        _tx(usd, "-450", FOOD)
        _tx(usd, "50", FOOD)
        _tx(usd, "-900", RENT)
        _tx(usd, "900", RENT, day="2028-02-29")
        _tx(usd, "-260", FUEL)
    report = budget_report.get_monthly_budget(usd, MONTH)

    # Case-insensitive group name, then category name; every active category has a row.
    assert [row.category_id for row in report.categories] == [
        FUEL,
        FOOD,
        RENT,
        FLIGHTS,
        PAY,
    ]
    assert _amounts(report, FOOD) == ("-500", "-400", "100")
    assert _amounts(report, FUEL) == ("-200", "-260", "-60")
    assert _amounts(report, PAY) == ("0", "5000", "5000")
    assert _amounts(report, RENT) == ("0", "0", "0")
    assert _row(report, PAY).target_amount is None
    assert report.quote_asset_id == USD
    assert report.summary.model_dump() == {
        "planned_inflow": "0",
        "planned_outflow": "-700",
        "planned_net": "-700",
        "inflow": "5000",
        "outflow": "-660",
        "net": "4340",
        "outflow_difference": "40",
        "uncategorized_inflow": "0",
        "uncategorized_outflow": "0",
        "is_valuation_complete": True,
        "missing_rate_asset_ids": [],
        "unknown_asset_ids": [],
    }


def test_uncategorized_splits_transfers_and_excluded_accounts(usd: Session) -> None:
    _set(usd, MONTH, PAY, _onward("100"))
    with ledger_commit(usd, actor="test", reason="Transactions"):
        parent = _tx(usd, "-20", None, is_split_parent=True)
        usd.flush()
        _tx(usd, "-8", RENT, parent_transaction_id=parent.id)
        _tx(usd, "-12", None, parent_transaction_id=parent.id)
        _tx(usd, "14", RENT, status="pending")
        _tx(usd, "90", PAY)
        _tx(usd, "-4", PAY)
        _tx(usd, "4", None)
        _tx(usd, "-45", None, account=2)
        _tx(usd, "-30", None, is_transfer=True)
        _tx(usd, "-9", FUEL, deleted_at=NOW)
        _tx(usd, "-90", FUEL, day="2028-01-31")
        _tx(usd, "-90", FUEL, day="2028-03-01")

    assert budget_report.get_monthly_budget(usd, MONTH).summary.outflow == "-57"
    exclude = BudgetAccountSettingIn(included=False)
    assert not budgets.set_account_inclusion(usd, 2, exclude).included
    head = system.list_ledger_commits(usd)[0]
    assert head.patches[0].table_name == "budget_excluded_account"
    budgets.set_account_inclusion(usd, 2, exclude)
    assert _head(usd) == head.id

    report = budget_report.get_monthly_budget(usd, MONTH)
    assert _amounts(report, RENT) == ("0", "6", "6")
    assert _amounts(report, FUEL) == ("0", "0", "0")
    summary = report.summary
    assert (summary.uncategorized_inflow, summary.uncategorized_outflow) == ("4", "-12")
    assert (summary.inflow, summary.outflow, summary.net) == ("96", "-12", "84")
    assert (summary.planned_inflow, summary.planned_net) == ("100", "100")
    assert summary.outflow_difference == "-12"
    budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=True))
    assert budget_report.get_monthly_budget(usd, MONTH).summary.outflow == "-57"


def test_archived_categories_have_rows_only_with_a_target_or_activity(
    february: Session,
) -> None:
    budgets.set_targets(
        february,
        "2028-01",
        {RENT: _onward("0"), FOOD: _onward("-6"), FLIGHTS: _onward("-7")},
        reason="Plan",
    )
    with ledger_commit(february, actor="test", reason="Activity"):
        _tx(february, "-9", FUEL)
        _tx(february, "9", FUEL)
        _tx(february, "-2", FLIGHTS)
        _tx(february, "-3", FUEL, day="2028-03-02")
    for category in (RENT, FOOD, FUEL, FLIGHTS, PAY):
        categories.update_category(february, category, ARCHIVE)
    categories.update_category_group(february, 1, ARCHIVE_GROUP)

    def rows(month: str) -> dict[int, tuple[str | None, str]]:
        report = budget_report.get_monthly_budget(february, month)
        return {r.category_id: (r.target_amount, r.actual) for r in report.categories}

    assert rows("2028-01") == {
        RENT: ("0", "0"),
        FOOD: ("-6", "0"),
        FLIGHTS: ("-7", "0"),
    }
    assert rows("2028-02") == {FUEL: (None, "0"), FLIGHTS: ("-7", "-2")}
    assert rows("2028-03") == {FUEL: (None, "-3")}
    assert rows("2028-04") == {}


def test_account_settings_are_ordered_like_funds(usd: Session) -> None:
    with ledger_commit(usd, actor="test", reason="More accounts"):
        for i, name in [(3, "bank"), (4, "Card"), (5, "Auto")]:
            usd.add(Account(id=i, name=name, **STAMPS))
    ordered = [setting.account_id for setting in budgets.list_account_settings(usd)]
    assert ordered == [s.account_id for s in funds.account_settings(usd)]
    assert ordered == [5, 2, 4, 1, 3]


def test_account_settings_survive_archiving(usd: Session) -> None:
    with ledger_commit(usd, actor="test", reason="History before archiving"):
        _tx(usd, "-15", RENT, account=1)
        _tx(usd, "-3", FOOD, account=2)
    budgets.set_account_inclusion(usd, 2, BudgetAccountSettingIn(included=False))
    settings = budgets.list_account_settings(usd)
    assert [(s.account_name, s.included) for s in settings] == [
        ("Card", False),
        ("Cash", True),
    ]
    for account in (1, 2):
        accounts.update_account(usd, account, AccountUpdateIn(status="archived"))
    assert budgets.list_account_settings(usd) == []
    assert budget_report.get_monthly_budget(usd, MONTH).summary.outflow == "-15"
    for included in (True, False):
        with pytest.raises(ConflictError):
            budgets.set_account_inclusion(
                usd, 2, BudgetAccountSettingIn(included=included)
            )
    with pytest.raises(NotFoundError):
        budgets.set_account_inclusion(usd, 404, BudgetAccountSettingIn(included=True))
    accounts.update_account(usd, 2, AccountUpdateIn(status="active"))
    assert [s.included for s in budgets.list_account_settings(usd)] == [False]


# ---------------------------------------------------------------------------
# Report: valuation
# ---------------------------------------------------------------------------


def test_quote_asset_and_month_bounds(db: Session) -> None:
    with pytest.raises(DomainValidationError):
        budget_report.get_monthly_budget(db, MONTH)
    with pytest.raises(DomainValidationError):
        budget_report.get_monthly_budget(db, MONTH, quote_asset_id=UNKNOWN)
    for missing in (404, 2**64):
        with pytest.raises(NotFoundError):
            budget_report.get_monthly_budget(db, MONTH, quote_asset_id=missing)
    _set(db, "1900-01", RENT, _onward("-10", EUR))
    _rate(db, EUR, USD, "1.5", "1900-01-31T23:59:59Z")
    with ledger_commit(db, actor="test", reason="December"):
        _tx(db, "-4", RENT, day="9999-12-31")
    month = budget_report.get_monthly_budget(db, "9999-12", quote_asset_id=USD)
    assert _amounts(month, RENT) == ("-15", "-4", "11")
    assert _row(month, RENT).baseline_effective_from == "1900-01"


def test_only_rates_into_base_value_both_directions(usd: Session) -> None:
    _rate(usd, EUR, USD, "1.25", "2028-01-01T00:00:00Z")
    _rate(usd, ETH, USD, "2500", "2028-01-01T00:00:00Z")
    _set(usd, MONTH, RENT, _onward("-200"))
    with ledger_commit(usd, actor="test", reason="Spend"):
        _tx(usd, "-100", RENT)
        _tx(usd, "0.5", PAY, asset=ETH)
        _tx(usd, "-3", FOOD, asset=EUR)
    report = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=EUR)
    assert _amounts(report, RENT) == ("-160", "-80", "80")
    assert _amounts(report, PAY) == ("0", "1000", "1000")
    assert _amounts(report, FOOD) == ("0", "-3", "-3")
    assert report.summary.is_valuation_complete


def test_rates_out_of_base_do_not_count_as_an_inverse(usd: Session) -> None:
    _rate(usd, USD, EUR, "0.8", "2028-01-01T00:00:00Z")
    _rate(usd, CAD, USD, "0.7", "2028-01-01T00:00:00Z")
    with ledger_commit(usd, actor="test", reason="Spend"):
        _tx(usd, "-100", RENT)
        _tx(usd, "-100", FOOD, asset=CAD)
    report = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=EUR)
    assert _row(report, RENT).actual == "-80"
    assert _row(report, FOOD).missing_rate_asset_ids == [CAD]

    # A zero rate from the quote asset into base cannot be inverted either.
    _rate(usd, EUR, USD, "0", "2028-01-01T00:00:00Z")
    report = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=EUR)
    assert _row(report, FOOD).missing_rate_asset_ids == [CAD]


def test_each_amount_uses_the_latest_rate_at_its_cutoff(usd: Session) -> None:
    _rate(usd, ETH, USD, "6", "2000-01-01T00:00:00Z")
    _rate(usd, EUR, USD, "2", "2000-01-01T00:00:00Z")
    _rate(usd, EUR, USD, "1.5", "2028-02-03T00:00:00Z")
    _rate(usd, ETH, EUR, "11", "2028-02-04T23:59:59Z")
    _rate(usd, ETH, EUR, "12", "2028-02-04T23:59:59Z")
    _rate(usd, ETH, EUR, "10.25", "2028-02-29T23:59:59Z")
    _rate(usd, ETH, EUR, "100", "2028-03-01T00:00:00Z")
    _set(usd, MONTH, RENT, _onward("-2", ETH))
    with ledger_commit(usd, actor="test", reason="Daily"):
        for day in ("02", "03", "04"):
            _tx(usd, "-1", RENT, day=f"2028-02-{day}", asset=ETH)
        _tx(usd, "1", PAY, day="2028-02-29", asset=ETH)
    result = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=EUR)
    row = _row(result, RENT)
    assert (row.target_amount, row.target_asset_id) == ("-2", ETH)
    # Via base at 6/2 and 6/1.5, then directly at the later of two equal timestamps.
    assert _amounts(result, RENT) == ("-20.5", "-19", "1.5")
    assert _row(result, PAY).actual == "10.25"
    assert result.summary.net == "-8.75"


def test_missing_rates_and_the_unknown_asset_count_as_zero(usd: Session) -> None:
    _set(usd, MONTH, FOOD, _onward("-10", CAD))
    _rate(usd, JPY, USD, "0")
    with ledger_commit(usd, actor="test", reason="Missing prices"):
        _tx(usd, "40", FOOD, asset=ETH)
        _tx(usd, "-12", FOOD)
        _tx(usd, "-7", FOOD, asset=UNKNOWN)
        _tx(usd, "10", PAY, asset=EUR)
        _tx(usd, "-3", None, asset=ETH)
        _tx(usd, "3", None, asset=UNKNOWN)
        _tx(usd, "-100", RENT, asset=JPY)
    result = budget_report.get_monthly_budget(usd, MONTH)

    partial = _row(result, FOOD)
    assert partial.target_amount == "-10"
    assert _amounts(result, FOOD) == ("0", "-12", "-12")
    assert partial.missing_rate_asset_ids == [ETH, CAD]
    assert partial.unknown_asset_ids == [UNKNOWN]
    assert not partial.is_valuation_complete
    # A recorded zero rate is a price, not a missing one.
    zero = _row(result, RENT)
    assert zero.is_valuation_complete and zero.actual == "0"

    assert result.summary.missing_rate_asset_ids == [EUR, ETH, CAD]
    assert result.summary.unknown_asset_ids == [UNKNOWN]
    assert not result.summary.is_valuation_complete
    assert result.summary.net == result.summary.outflow == "-12"


def test_null_and_zero_amounts_need_no_rate(february: Session) -> None:
    budgets.set_targets(
        february, MONTH, {RENT: _onward("0", ETH), FOOD: _onward(None)}, reason="Plan"
    )
    categories.update_category(february, FUEL, ARCHIVE)
    categories.update_category(february, FLIGHTS, ARCHIVE)
    with ledger_commit(february, actor="test", reason="Zero amounts"):
        _tx(february, "0", FOOD, asset=ETH)
        _tx(february, "0", None, asset=ETH)
        _tx(february, "0", None, asset=UNKNOWN)
        _tx(february, "0", FUEL, asset=UNKNOWN)
    report = budget_report.get_monthly_budget(february, MONTH)
    assert report.summary.is_valuation_complete
    assert all(row.is_valuation_complete for row in report.categories)
    assert _row(report, RENT).target_amount == "0"
    assert _row(report, FOOD).target_amount is None
    # A zero transaction still gives its archived category a row.
    assert {row.category_id for row in report.categories} == {RENT, FOOD, PAY, FUEL}


def test_a_zero_transaction_delays_the_stop_month(february: Session) -> None:
    _set(february, "2028-01", RENT, _onward("-5"))
    with ledger_commit(february, actor="test", reason="Zero amount"):
        _tx(february, "0", RENT)
    categories.update_category(february, RENT, ARCHIVE)
    assert _stored(february, RENT)[-1] == ("2028-03", "onward", None)


def test_summary_adds_amounts_rounded_once_per_row(usd: Session) -> None:
    huge = "9" * 38
    budgets.set_targets(
        usd, MONTH, {RENT: _onward(f"-{huge}"), FOOD: _onward(f"-{huge}")}, reason="Big"
    )
    _rate(usd, EUR, USD, "0.5", "2028-02-01T00:00:00Z")
    with ledger_commit(usd, actor="test", reason="Tiny and large amounts"):
        _tx(usd, f"-{huge}", RENT)
        _tx(usd, f"-{TINY}", RENT)
        _tx(usd, huge, RENT)
        # Half a unit rounds away from zero in each row; two halves make one unit.
        _tx(usd, f"-{TINY}", FOOD, asset=EUR)
        _tx(usd, f"-{TINY}", FUEL, asset=EUR)
        _tx(usd, TINY, PAY, asset=EUR)
        _tx(usd, TINY, PAY, asset=EUR)
    with localcontext(prec=4):
        result = budget_report.get_monthly_budget(usd, MONTH)
    assert [_row(result, c).actual for c in (RENT, FOOD, FUEL, PAY)] == [
        f"-{TINY}",
        f"-{TINY}",
        f"-{TINY}",
        TINY,
    ]
    assert _row(result, RENT).difference == f"{int(huge) - 1}.{'9' * 18}"
    assert result.summary.outflow == "-0.000000000000000003"
    assert result.summary.net == "-0.000000000000000002"
    assert result.summary.planned_outflow == f"-{int(huge) * 2}"


def test_wide_amounts_survive_a_division_by_a_tiny_rate(usd: Session) -> None:
    _rate(usd, EUR, USD, "0.000000000000000003")
    wide = "3" * 20 + "." + "3" * 18
    with ledger_commit(usd, actor="test", reason="Wide"):
        _tx(usd, wide, PAY)
    report = budget_report.get_monthly_budget(usd, MONTH, quote_asset_id=EUR)
    assert _row(report, PAY).actual == "1" * 38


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
            _tx(writer, "-10", FOOD)
            _tx(writer, "-7", None)

    event.listen(engine, "before_cursor_execute", create_category_between_reads)
    try:
        first = budget_report.get_monthly_budget(usd, MONTH)
    finally:
        event.remove(engine, "before_cursor_execute", create_category_between_reads)

    assert inserted
    assert first.summary.inflow == first.summary.outflow == "0"
    assert all(row.category_id != 6 for row in first.categories)
    with ledger_commit(usd, actor="test", reason="Already writing"):
        _tx(usd, "-1", 6)
        usd.flush()
        second = budget_report.get_monthly_budget(usd, MONTH)
        assert second.summary.outflow == "-141"
        _tx(usd, "-2", 6)
    assert budget_report.get_monthly_budget(usd, MONTH).summary.outflow == "-143"
