"""Allocation invariants on a trigger-enforced SQLite database."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from app import schemas as s
from app.db import Base, build_engine, build_session_factory
from app.ledger import install_ledger_triggers, ledger_commit
from app.models import (
    Account,
    AllocationEdge,
    Asset,
    AssetRate,
    Holding,
    HoldingSnapshot,
)
from app.services import accounts, funds
from app.services.errors import ConflictError, DomainValidationError, NotFoundError
from app.services.fund_evaluation import evaluate, partition, resolve_rate
from app.services.system import get_health
from pydantic import ValidationError
from sqlalchemy import Connection, event
from sqlalchemy.orm import Session

EARLY = "2025-01-01T00:00:00Z"
LATE = "2025-02-01T00:00:00Z"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = build_engine(f"sqlite:///{tmp_path / 'graph.db'}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    with build_session_factory(engine)() as session:
        now = {"created_at": EARLY, "updated_at": EARLY}
        with ledger_commit(session, actor="test", reason="Seed positions"):
            session.add_all([Asset(id=i, name=str(i), **now) for i in (1, 2, 3)])
            session.add_all([Account(id=i, name=str(i), **now) for i in (1, 2)])
            session.flush()
            session.add_all(
                [
                    Holding(id=1, account_id=1, asset_id=1, quantity="10", **now),
                    Holding(id=2, account_id=2, asset_id=1, quantity="5", **now),
                    Holding(id=3, account_id=2, asset_id=3, quantity="-2", **now),
                ]
            )
            session.flush()
            for when, qty, rate in ((EARLY, "3", "2"), (LATE, "10", "4")):
                session.add(
                    HoldingSnapshot(
                        holding_id=1, quantity=qty, as_of=when, created_at=when
                    )
                )
                session.add(
                    AssetRate(
                        asset_id=1,
                        quote_asset_id=2,
                        rate=rate,
                        as_of=when,
                        created_at=when,
                    )
                )
        yield session
    engine.dispose()


def rules(*items: dict[str, object]) -> s.AllocationRulesIn:
    return s.AllocationRulesIn.model_validate({"rules": items})


def test_merge_waterfall_and_split(db: Session) -> None:
    fund = funds.save_fund(db, s.AllocationNodeCreateIn(name="Cash"))
    tail = funds.save_pool(db, s.AllocationNodeCreateIn(name="Surplus"))
    head = funds.save_pool(db, s.AllocationNodeCreateIn(name="Combined"))
    for key in (1, 2):
        funds.replace_rules(
            db,
            rules({"rule_kind": "remainder", "target_pool_id": head.id}),
            account_id=key,
        )
    edges = funds.replace_rules(
        db,
        rules(
            {
                "rule_kind": "fixed",
                "asset_id": 1,
                "quantity": "5",
                "target_fund_id": fund.id,
            },
            {"rule_kind": "remainder", "target_pool_id": tail.id},
            {
                "rule_kind": "fixed",
                "asset_id": 3,
                "quantity": "8",
                "target_fund_id": fund.id,
            },
        ),
        pool_id=head.id,
    )
    assert [e.priority for e in edges] == [1, None, 2]
    funds.replace_rules(
        db,
        rules({"rule_kind": "percent", "percent": "20", "target_fund_id": fund.id}),
        pool_id=tail.id,
    )
    result = evaluate(db, None, 2)
    assert result.funds[0].holdings == {1: "7", 3: "-0.4"}
    assert result.funds[0].valued_total == "28"
    assert result.funds[0].missing_rate_asset_ids == [3]
    assert not result.funds[0].is_valuation_complete
    assert result.unallocated.holdings == {1: "8", 3: "-1.6"}
    assert result.unallocated.sources[0].source_pool_id == tail.id
    assert result.warnings[0].edge_id == edges[-1].id
    assert (
        next(e for e in result.edges if e.id == edges[-1].id).shortfall_quantity == "8"
    )
    before = get_health(db, version="test").head_commit_id
    with pytest.raises(DomainValidationError):
        funds.replace_rules(
            db,
            rules({"rule_kind": "remainder", "target_pool_id": head.id}),
            pool_id=tail.id,
        )
    assert before == get_health(db, version="test").head_commit_id
    assert result == evaluate(db, None, 2)


def test_history_and_missing_base(db: Session) -> None:
    with pytest.raises(DomainValidationError):
        evaluate(db, None, None)
    with pytest.raises(DomainValidationError):
        evaluate(db, "2025-01-01", 2)
    historical = evaluate(db, EARLY, 2)
    assert historical.unallocated.holdings == {1: "3"}
    assert historical.unallocated.valued_total == "6"
    assert historical.unallocated.is_valuation_complete
    assert evaluate(db, LATE, 2).unallocated.valued_total == "40"
    assert evaluate(db, None, 2).unallocated.valued_total == "60"


def test_archive_and_exclusion(db: Session) -> None:
    fund = funds.save_fund(db, s.AllocationNodeCreateIn(name="Tax"))
    with pytest.raises(ConflictError):
        funds.save_fund(db, s.AllocationNodeCreateIn(name=" tax "))
    funds.replace_rules(
        db,
        rules({"rule_kind": "asset", "asset_id": 1, "target_fund_id": fund.id}),
        account_id=1,
    )
    exclude = s.FundAccountSettingIn(included=False)
    with pytest.raises(ConflictError):
        accounts.update_account(db, 1, s.AccountUpdateIn(status="archived"))
    with pytest.raises(ConflictError):
        funds.set_inclusion(db, 1, exclude)
    with pytest.raises(ConflictError):
        funds.save_fund(db, s.AllocationNodeUpdateIn(status="archived"), fund.id)
    funds.replace_rules(db, rules(), account_id=1)
    funds.set_inclusion(db, 1, exclude)
    assert [a.id for a in evaluate(db, None, 1).accounts] == [2]
    with pytest.raises(ConflictError):
        funds.replace_rules(db, rules(), account_id=1)
    funds.set_inclusion(db, 1, s.FundAccountSettingIn(included=True))
    assert evaluate(db, None, 1).unallocated.holdings == {1: "15", 3: "-2"}


@pytest.mark.parametrize(
    "qty", ["0.000000000000000001", "-0.000000000000000001", "100", "-9.1"]
)
def test_full_split_dust(qty: str) -> None:
    basket = {1: Decimal(qty)}
    edges = [AllocationEdge(id=i, rule_kind="percent", percent="50") for i in (1, 2)]
    sent, residual, short = partition(basket, edges)
    assert not residual and not short
    assert sent[1][1] + sent[2][1] == basket[1]
    if abs(basket[1]) == Decimal("1e-18"):
        assert sent[1] == basket


def test_rates() -> None:
    rates = {(1, 3): Decimal(6), (2, 3): Decimal(2)}
    assert resolve_rate(2, 2, None, {}) == 1
    assert resolve_rate(1, 2, 3, rates) == 3
    assert resolve_rate(3, 2, 3, rates) == Decimal("0.5")
    rates[2, 3] = Decimal(0)
    assert resolve_rate(1, 2, 3, rates) is None
    rates[1, 2] = Decimal(0)
    assert resolve_rate(1, 2, 3, rates) == 0


@pytest.mark.parametrize(
    "bad",
    [
        [{"rule_kind": "percent", "percent": "100"}, {"rule_kind": "remainder"}],
        [
            {"rule_kind": "percent", "percent": "99.999999999999999999"},
            {"rule_kind": "percent", "percent": "0.000000000000000002"},
        ],
        [{"rule_kind": "asset", "asset_id": 1}] * 2,
        [{"rule_kind": "remainder"}] * 2,
        [
            {"rule_kind": "fixed", "quantity": "1", "asset_id": 2},
            {"rule_kind": "asset", "asset_id": 1},
        ],
        [{"rule_kind": "fixed", "quantity": "0", "asset_id": 1}],
        [{"rule_kind": "percent", "percent": 20}],
        [{"rule_kind": "remainder", "asset_id": 1}],
        [{"rule_kind": "remainder", "target_pool_id": 1}],
    ],
)
def test_rule_validation(bad: list[dict[str, object]]) -> None:
    with pytest.raises(ValidationError):
        rules(*[dict(target_fund_id=1, **item) for item in bad])


def test_graph_and_rates_share_a_read_snapshot(db: Session) -> None:
    reader = db.connection()
    changed = False

    def replace_graph(
        conn: Connection, cursor: object, stmt: str, *args: object
    ) -> None:
        nonlocal changed
        if changed or "FROM allocation_edge" not in stmt:
            return
        changed = True
        with build_session_factory(conn.engine)() as writer:
            fund = funds.save_fund(writer, s.AllocationNodeCreateIn(name="New"))
            funds.replace_rules(
                writer,
                rules({"target_fund_id": fund.id, "rule_kind": "remainder"}),
                account_id=1,
            )
            with ledger_commit(writer, actor="test", reason="New price"):
                writer.add(
                    AssetRate(
                        asset_id=1,
                        quote_asset_id=2,
                        rate="5",
                        as_of=LATE,
                        created_at=LATE,
                    )
                )

    event.listen(reader, "before_cursor_execute", replace_graph)
    try:
        before = evaluate(db, None, 2)
    finally:
        event.remove(reader, "before_cursor_execute", replace_graph)
    assert changed
    assert before.funds == [] and before.edges == []
    assert before.unallocated.valued_total == "60"
    after = evaluate(db, None, 2)
    assert after.funds[0].valued_total == "50"
    assert after.unallocated.valued_total == "25"


def test_wide_identity_valuation_in_existing_transaction(db: Session) -> None:
    whole = "9" * 38
    with ledger_commit(db, actor="test", reason="Wide balance"):
        first = db.get(Holding, 1)
        second = db.get(Holding, 2)
        assert first and second
        first.quantity = whole
        second.quantity = "0.000000000000000001"
        db.flush()
        result = evaluate(db, None, 1)
        assert result.unallocated.valued_total == whole + ".000000000000000001"
        assert db.connection().connection.driver_connection.in_transaction


@pytest.mark.parametrize("save", [funds.save_fund, funds.save_pool])
def test_casefolded_name_conflicts(db: Session, save) -> None:
    original = save(db, s.AllocationNodeCreateIn(name="Épargne"))
    other = save(db, s.AllocationNodeCreateIn(name="Autre"))
    with pytest.raises(NotFoundError):
        save(db, s.AllocationNodeUpdateIn(name="Épargne"), other.id + 1)
    with pytest.raises(ConflictError):
        save(db, s.AllocationNodeCreateIn(name="épargne"))
    with pytest.raises(ConflictError):
        save(db, s.AllocationNodeUpdateIn(name="épargne"), other.id)
    assert (
        save(db, s.AllocationNodeUpdateIn(name="épargne"), original.id).name
        == "épargne"
    )


def test_noop_mutations_do_not_commit(db: Session) -> None:
    fund = funds.save_fund(
        db, s.AllocationNodeCreateIn(name="Reserve", notes="Cash buffer", sort_order=2)
    )
    pool = funds.save_pool(
        db, s.AllocationNodeCreateIn(name="Hub", notes="Router", sort_order=1)
    )
    before = get_health(db, version="test").head_commit_id

    for save, node in ((funds.save_fund, fund), (funds.save_pool, pool)):
        unchanged = save(db, s.AllocationNodeUpdateIn(), node.id)
        assert unchanged.updated_at == node.updated_at
        same_values = save(
            db,
            s.AllocationNodeUpdateIn(
                name=node.name,
                notes=node.notes,
                sort_order=node.sort_order,
                status=node.status,
            ),
            node.id,
        )
        assert same_values.updated_at == node.updated_at
    assert get_health(db, version="test").head_commit_id == before

    assert funds.set_inclusion(db, 1, s.FundAccountSettingIn(included=True)).included
    assert get_health(db, version="test").head_commit_id == before

    assert not funds.set_inclusion(
        db, 1, s.FundAccountSettingIn(included=False)
    ).included
    excluded_head = get_health(db, version="test").head_commit_id
    assert excluded_head != before
    assert not funds.set_inclusion(
        db, 1, s.FundAccountSettingIn(included=False)
    ).included
    assert get_health(db, version="test").head_commit_id == excluded_head

    funds.set_inclusion(db, 1, s.FundAccountSettingIn(included=True))
    re_included_head = get_health(db, version="test").head_commit_id
    assert funds.replace_rules(db, rules(), account_id=1) == []
    assert funds.replace_rules(db, rules(), pool_id=pool.id) == []
    assert get_health(db, version="test").head_commit_id == re_included_head


def test_unarchive_clear_notes_and_error_guards(db: Session) -> None:
    for save in (funds.save_fund, funds.save_pool):
        node = save(db, s.AllocationNodeCreateIn(name="Temp", notes="Keep"))
        cleared = save(
            db, s.AllocationNodeUpdateIn.model_validate({"notes": None}), node.id
        )
        assert cleared.notes is None
        archived = save(db, s.AllocationNodeUpdateIn(status="archived"), node.id)
        assert archived.status == "archived" and archived.archived_at is not None
        reactivated = save(db, s.AllocationNodeUpdateIn(status="active"), node.id)
        assert reactivated.status == "active" and reactivated.archived_at is None

    fund = funds.save_fund(db, s.AllocationNodeCreateIn(name="Target"))
    for bad_rule in (
        {"rule_kind": "asset", "asset_id": 9999, "target_fund_id": fund.id},
        {
            "rule_kind": "fixed",
            "asset_id": 9999,
            "quantity": "10",
            "target_fund_id": fund.id,
        },
    ):
        with pytest.raises(NotFoundError):
            funds.replace_rules(db, rules(bad_rule), account_id=1)

    with pytest.raises(NotFoundError):
        funds.set_inclusion(db, 9999, s.FundAccountSettingIn(included=False))
    accounts.update_account(db, 2, s.AccountUpdateIn(status="archived"))
    with pytest.raises(ConflictError):
        funds.set_inclusion(db, 2, s.FundAccountSettingIn(included=False))

    with pytest.raises(ValidationError, match="percent"):
        rules({"rule_kind": "percent", "percent": "abc", "target_fund_id": fund.id})
