"""Unit tests for the strict SQLite trigger-enforced git-like ledger history engine."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from app import models
from app.db import Base, build_engine, build_session_factory
from app.ledger import (
    LedgerCommit,
    LedgerPatch,
    compute_patch_diff,
    install_ledger_triggers,
    ledger_commit,
)
from app.models import AppSetting
from sqlalchemy import Engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

_ = models.__all__


@pytest.fixture()
def db_session(tmp_path: Path) -> Session:
    engine = build_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    factory = build_session_factory(engine)
    with factory() as session:
        yield session
    engine.dispose()


def test_direct_writes_without_commit_context_are_aborted(db_session: Session) -> None:
    db_session.add(AppSetting(key="rogue", value="nope"))
    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.commit()
    db_session.rollback()

    with ledger_commit(db_session, actor="test", reason="Seed setting"):
        db_session.add(AppSetting(key="timezone", value="UTC"))

    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.execute(
            text("UPDATE app_setting SET value = 'Tampered' WHERE key = 'timezone'")
        )
    db_session.rollback()

    with pytest.raises(IntegrityError, match="requires an active ledger_commit"):
        db_session.execute(text("DELETE FROM app_setting WHERE key = 'timezone'"))
    db_session.rollback()


def test_commits_form_linear_chain_and_capture_exact_field_diffs(
    db_session: Session,
) -> None:
    with ledger_commit(db_session, actor="user", reason="Set initial timezone") as c1:
        setting = AppSetting(key="timezone", value="UTC")
        db_session.add(setting)

    with ledger_commit(
        db_session, actor="user", reason="Switch timezone to Pacific"
    ) as c2:
        setting.value = "America/Los_Angeles"

    # No-op update must not create spurious patches.
    with ledger_commit(db_session, actor="user", reason="No-op save") as c3:
        db_session.execute(
            text("UPDATE app_setting SET value = value WHERE key = 'timezone'")
        )

    with ledger_commit(db_session, actor="user", reason="Remove setting") as c4:
        db_session.delete(setting)

    commits = db_session.scalars(select(LedgerCommit).order_by(LedgerCommit.id)).all()
    assert [c.id for c in commits] == [c1, c2, c3, c4]
    assert [c.parent_id for c in commits] == [None, c1, c2, c3]

    c2_patches = db_session.scalars(
        select(LedgerPatch).where(LedgerPatch.commit_id == c2)
    ).all()
    assert len(c2_patches) == 1
    patch = c2_patches[0]
    assert patch.table_name == "app_setting"
    assert patch.row_pk == "timezone"
    assert patch.op == "update"
    diff = compute_patch_diff(patch.before_json, patch.after_json)
    assert diff == {"value": {"old": "UTC", "new": "America/Los_Angeles"}}

    c3_patches = db_session.scalars(
        select(LedgerPatch).where(LedgerPatch.commit_id == c3)
    ).all()
    assert c3_patches == []

    c4_patches = db_session.scalars(
        select(LedgerPatch).where(LedgerPatch.commit_id == c4)
    ).all()
    assert len(c4_patches) == 1
    assert c4_patches[0].op == "delete"


def test_exception_rolls_back_commit_and_patches_atomically(
    db_session: Session,
) -> None:
    with (
        pytest.raises(RuntimeError, match="boom"),
        ledger_commit(db_session, actor="test", reason="Failing transaction"),
    ):
        db_session.add(AppSetting(key="rolled_back", value="1"))
        db_session.flush()
        raise RuntimeError("boom")

    assert db_session.scalars(select(AppSetting)).all() == []
    assert db_session.scalars(select(LedgerCommit)).all() == []
    assert db_session.scalars(select(LedgerPatch)).all() == []


def test_history_tables_are_strictly_append_only_and_chain_verified(
    db_session: Session,
) -> None:
    with ledger_commit(db_session, actor="test", reason="Genesis commit") as c1:
        db_session.add(AppSetting(key="currency", value="USD"))

    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(
            text("UPDATE ledger_commit SET reason = 'Rewritten' WHERE id = 1")
        )
    db_session.rollback()

    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(text("DELETE FROM ledger_commit WHERE id = 1"))
    db_session.rollback()

    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(text("UPDATE ledger_patch SET op = 'delete' WHERE id = 1"))
    db_session.rollback()

    with pytest.raises(IntegrityError, match="append-only"):
        db_session.execute(text("DELETE FROM ledger_patch WHERE id = 1"))
    db_session.rollback()

    with pytest.raises(IntegrityError, match="parent_id must match current HEAD"):
        db_session.execute(
            text(
                "INSERT INTO ledger_commit (parent_id, created_at, actor, reason, metadata_json) "
                "VALUES (NULL, '2026-12-15T00:00:00Z', 'rogue', 'Fork attempt', '{}')"
            )
        )
    db_session.rollback()

    with (
        pytest.raises(RuntimeError, match="Nested ledger_commit"),
        ledger_commit(db_session, actor="test", reason="Outer"),
        ledger_commit(db_session, actor="test", reason="Inner"),
    ):
        pass

    assert db_session.scalar(select(LedgerCommit.id).where(LedgerCommit.id == c1)) == c1


def test_redacted_columns_hook_hides_secret_values_in_patches(tmp_path: Path) -> None:
    engine = build_engine(f"sqlite:///{tmp_path / 'redacted.db'}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(
                conn,
                Base.metadata,
                redacted_columns=frozenset({("app_setting", "value")}),
            )
        factory = build_session_factory(engine)
        with factory() as session:
            with ledger_commit(session, actor="user", reason="Store secret"):
                row = AppSetting(key="api_secret", value="TOP-SECRET-1")
                session.add(row)

            with ledger_commit(session, actor="user", reason="Rotate secret") as c2:
                row.value = "TOP-SECRET-2"

            patches = session.scalars(
                select(LedgerPatch).order_by(LedgerPatch.id)
            ).all()
            for p in patches:
                assert "TOP-SECRET" not in (p.before_json or "")
                assert "TOP-SECRET" not in (p.after_json or "")

            rot_patch = next(p for p in patches if p.commit_id == c2)
            diff = compute_patch_diff(rot_patch.before_json, rot_patch.after_json)
            assert diff["value"] == {"old": "[REDACTED:prev]", "new": "[REDACTED:next]"}
    finally:
        engine.dispose()


_HEAD_READ = "SELECT MAX(id) FROM ledger_commit"


@pytest.fixture()
def file_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = build_engine(f"sqlite:///{tmp_path / 'concurrent.db'}")
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        install_ledger_triggers(conn, Base.metadata)
    yield engine
    engine.dispose()


def _driver_in_transaction(session: Session) -> bool:
    return bool(session.connection().connection.driver_connection.in_transaction)


def _write_lock_is_free(db_path: str) -> bool:
    probe = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        probe.close()


def _run_concurrent_writers(
    engine: Engine,
    count: int,
    write: Callable[[Session, int], None],
) -> list[BaseException]:
    """Run `write` on `count` threads, each with its own pooled connection, started together.

    A short pause after each HEAD read widens the window between reading `MAX(id)` and
    inserting the commit row, so an unserialized ledger_commit() loses the race reliably.
    """
    factory: sessionmaker[Session] = build_session_factory(engine)
    barrier = threading.Barrier(count)

    def pause_after_head_read(_conn: Any, _cursor: Any, stmt: str, *_args: Any) -> None:
        if stmt == _HEAD_READ:
            time.sleep(0.02)

    def worker(index: int) -> None:
        with factory() as session:
            barrier.wait(timeout=10)
            write(session, index)

    event.listen(engine, "after_cursor_execute", pause_after_head_read)
    try:
        with ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(worker, i) for i in range(count)]
            outcomes = [future.exception(timeout=60) for future in futures]
    finally:
        event.remove(engine, "after_cursor_execute", pause_after_head_read)
    return [exc for exc in outcomes if exc is not None]


def _assert_linear_chain_with_one_setting_patch_each(
    engine: Engine, count: int
) -> None:
    factory = build_session_factory(engine)
    with factory() as session:
        commits = session.scalars(select(LedgerCommit).order_by(LedgerCommit.id)).all()
        assert [c.id for c in commits] == list(range(1, count + 1))
        assert [c.parent_id for c in commits] == [None, *range(1, count)]

        patches = session.scalars(select(LedgerPatch).order_by(LedgerPatch.id)).all()
        assert len(patches) == count
        assert sorted(p.commit_id for p in patches) == [c.id for c in commits]
        assert all(p.table_name == "app_setting" and p.op == "insert" for p in patches)

        keys = {p.commit_id: p.row_pk for p in patches}
        reasons = {c.id: c.reason for c in commits}
        for commit_id, key in keys.items():
            assert reasons[commit_id] == f"Write {key}"
        assert sorted(keys.values()) == sorted(f"k{i}" for i in range(count))
        assert sorted(s.key for s in session.scalars(select(AppSetting))) == sorted(
            keys.values()
        )
        assert session.scalar(text("SELECT COUNT(*) FROM _ledger_active_commit")) == 0


@pytest.mark.parametrize("count", [8, 10])
def test_concurrent_ledger_commits_serialize_into_linear_chain(
    file_engine: Engine, count: int
) -> None:
    def write(session: Session, index: int) -> None:
        with ledger_commit(session, actor="test", reason=f"Write k{index}"):
            session.add(AppSetting(key=f"k{index}", value=str(index)))

    errors = _run_concurrent_writers(file_engine, count, write)

    assert errors == []
    _assert_linear_chain_with_one_setting_patch_each(file_engine, count)


def test_concurrent_sessions_with_prior_reads_serialize_cleanly(
    file_engine: Engine,
) -> None:
    count = 8
    seen_pre_read_state: list[tuple[bool, bool]] = []

    def write(session: Session, index: int) -> None:
        session.scalars(select(AppSetting)).all()
        session.scalar(select(LedgerCommit.id).order_by(LedgerCommit.id.desc()))
        seen_pre_read_state.append(
            (session.in_transaction(), _driver_in_transaction(session))
        )
        with ledger_commit(session, actor="test", reason=f"Write k{index}"):
            session.add(AppSetting(key=f"k{index}", value=str(index)))

    errors = _run_concurrent_writers(file_engine, count, write)

    assert errors == []
    assert seen_pre_read_state == [(True, False)] * count
    _assert_linear_chain_with_one_setting_patch_each(file_engine, count)


def test_ledger_commit_holds_write_lock_before_reading_head(
    file_engine: Engine,
) -> None:
    factory = build_session_factory(file_engine)
    db_path = str(file_engine.url.database)
    lock_state_at_head_read: list[tuple[bool, bool]] = []

    with factory() as session:
        session.scalars(select(AppSetting)).all()
        conn = session.connection()

        def record_lock_state(_conn: Any, _cursor: Any, stmt: str, *_args: Any) -> None:
            if stmt == _HEAD_READ:
                lock_state_at_head_read.append(
                    (_driver_in_transaction(session), _write_lock_is_free(db_path))
                )

        event.listen(conn, "before_cursor_execute", record_lock_state)
        try:
            with ledger_commit(session, actor="test", reason="Locked write"):
                session.add(AppSetting(key="locked", value="1"))
        finally:
            event.remove(conn, "before_cursor_execute", record_lock_state)

        assert lock_state_at_head_read == [(True, False)]
        assert _driver_in_transaction(session) is False
        assert _write_lock_is_free(db_path) is True


def test_blank_actor_or_reason_has_no_database_side_effects(
    file_engine: Engine,
) -> None:
    factory = build_session_factory(file_engine)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, stmt: str, *_args: Any) -> None:
        statements.append(stmt)

    event.listen(file_engine, "before_cursor_execute", record)
    try:
        with factory() as session:
            for actor, reason in (("  ", "Valid"), ("test", "   ")):
                with (
                    pytest.raises(ValueError, match="non-empty"),
                    ledger_commit(session, actor=actor, reason=reason),
                ):
                    pytest.fail("body must not run")
    finally:
        event.remove(file_engine, "before_cursor_execute", record)

    assert statements == []


def test_failure_after_begin_immediate_rolls_back_and_releases_lock(
    file_engine: Engine,
) -> None:
    factory = build_session_factory(file_engine)
    db_path = str(file_engine.url.database)

    with factory() as session:
        conn = session.connection()

        def fail_on_active_marker(
            _conn: Any, _cursor: Any, stmt: str, *_args: Any
        ) -> None:
            if stmt.startswith("INSERT INTO _ledger_active_commit"):
                raise RuntimeError("injected failure")

        event.listen(conn, "before_cursor_execute", fail_on_active_marker)
        try:
            with (
                pytest.raises(RuntimeError, match="injected failure"),
                ledger_commit(session, actor="test", reason="Never opened"),
            ):
                pytest.fail("body must not run")
        finally:
            event.remove(conn, "before_cursor_execute", fail_on_active_marker)

        assert _driver_in_transaction(session) is False
        assert _write_lock_is_free(db_path) is True
        assert session.scalars(select(LedgerCommit)).all() == []
        assert session.scalar(text("SELECT COUNT(*) FROM _ledger_active_commit")) == 0

        with ledger_commit(session, actor="test", reason="Recovered") as commit_id:
            session.add(AppSetting(key="after_failure", value="1"))
        assert commit_id == 1


def test_body_exception_rolls_back_and_releases_lock(file_engine: Engine) -> None:
    factory = build_session_factory(file_engine)
    db_path = str(file_engine.url.database)

    with factory() as session:
        with (
            pytest.raises(KeyboardInterrupt),
            ledger_commit(session, actor="test", reason="Interrupted"),
        ):
            session.add(AppSetting(key="partial", value="1"))
            session.flush()
            raise KeyboardInterrupt

        assert _driver_in_transaction(session) is False
        assert _write_lock_is_free(db_path) is True
        assert session.scalars(select(AppSetting)).all() == []
        assert session.scalars(select(LedgerCommit)).all() == []
        assert session.scalars(select(LedgerPatch)).all() == []


def test_nested_ledger_commit_leaves_outer_transaction_open(
    file_engine: Engine,
) -> None:
    factory = build_session_factory(file_engine)

    with factory() as session:
        with ledger_commit(session, actor="test", reason="Outer") as outer_id:
            session.add(AppSetting(key="outer", value="1"))
            session.flush()
            with (
                pytest.raises(RuntimeError, match="Nested ledger_commit"),
                ledger_commit(session, actor="test", reason="Inner"),
            ):
                pytest.fail("body must not run")
            assert _driver_in_transaction(session) is True

        assert _driver_in_transaction(session) is False
        commits = session.scalars(select(LedgerCommit)).all()
        assert [(c.id, c.reason) for c in commits] == [(outer_id, "Outer")]
        assert [s.key for s in session.scalars(select(AppSetting))] == ["outer"]


def test_nested_ledger_commit_error_propagating_rolls_back_outer(
    file_engine: Engine,
) -> None:
    factory = build_session_factory(file_engine)
    db_path = str(file_engine.url.database)

    with factory() as session:
        with (
            pytest.raises(RuntimeError, match="Nested ledger_commit"),
            ledger_commit(session, actor="test", reason="Outer"),
        ):
            session.add(AppSetting(key="outer", value="1"))
            session.flush()
            with ledger_commit(session, actor="test", reason="Inner"):
                pytest.fail("body must not run")

        assert _driver_in_transaction(session) is False
        assert _write_lock_is_free(db_path) is True
        assert session.scalars(select(AppSetting)).all() == []
        assert session.scalars(select(LedgerCommit)).all() == []


def test_caller_managed_transaction_skips_begin_immediate(file_engine: Engine) -> None:
    factory = build_session_factory(file_engine)
    statements: list[str] = []

    with factory() as session:
        conn = session.connection()
        conn.exec_driver_sql("BEGIN")
        assert _driver_in_transaction(session) is True

        def record(_conn: Any, _cursor: Any, stmt: str, *_args: Any) -> None:
            statements.append(stmt)

        event.listen(conn, "before_cursor_execute", record)
        try:
            with ledger_commit(
                session, actor="test", reason="Caller managed"
            ) as commit_id:
                session.add(AppSetting(key="managed", value="1"))
        finally:
            event.remove(conn, "before_cursor_execute", record)

        assert "BEGIN IMMEDIATE" not in statements
        assert commit_id == 1
        assert _driver_in_transaction(session) is False
        assert [s.key for s in session.scalars(select(AppSetting))] == ["managed"]
