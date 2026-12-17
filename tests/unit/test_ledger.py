"""Unit tests for the strict SQLite trigger-enforced git-like ledger history engine."""

from __future__ import annotations

from pathlib import Path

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
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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


def test_commit_waiting_for_another_writer_extends_the_new_head(
    db_session: Session,
) -> None:
    engine = db_session.get_bind()
    other_ids: list[int] = []

    def commit_first(conn: object, cursor: object, sql: str, *args: object) -> None:
        if other_ids or not sql.startswith("INSERT INTO ledger_commit"):
            return
        other_ids.append(0)
        with (
            build_session_factory(engine)() as other,
            ledger_commit(other, actor="other", reason="First") as commit_id,
        ):
            other_ids[0] = commit_id

    event.listen(engine, "before_cursor_execute", commit_first)
    try:
        with ledger_commit(db_session, actor="test", reason="Second") as second:
            db_session.add(AppSetting(key="timezone", value="UTC"))
    finally:
        event.remove(engine, "before_cursor_execute", commit_first)

    commits = db_session.scalars(select(LedgerCommit).order_by(LedgerCommit.id)).all()
    assert [(c.id, c.parent_id) for c in commits] == [
        (other_ids[0], None),
        (second, other_ids[0]),
    ]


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
