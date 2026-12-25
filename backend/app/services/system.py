"""Core system services: health, runtime settings, and ledger history inspection."""

from __future__ import annotations

from collections import defaultdict
from typing import Literal, cast

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from ..ledger import LedgerCommit, LedgerPatch, compute_patch_diff, ledger_commit
from ..models import AppSetting
from ..schemas import (
    HealthOut,
    LedgerCommitOut,
    LedgerPatchOut,
    PatchFieldDiffOut,
    SettingOut,
)
from ..validation import parse_positive_int64_str
from .accounts import load_asset
from .errors import DomainValidationError, NotFoundError

BASE_ASSET_ID_KEY = "base_asset_id"


def get_health(session: Session, *, version: str) -> HealthOut:
    head = session.scalar(select(func.max(LedgerCommit.id)))
    count = int(session.scalar(select(func.count(LedgerCommit.id))) or 0)
    return HealthOut(status="ok", version=version, head_commit_id=head, commit_count=count)


def list_settings(session: Session) -> list[SettingOut]:
    rows = session.scalars(select(AppSetting).order_by(AppSetting.key)).all()
    return [SettingOut(key=r.key, value=r.value) for r in rows]


def _parse_base_asset_id(raw: str) -> int:
    try:
        return parse_positive_int64_str(raw, field=BASE_ASSET_ID_KEY)
    except OverflowError as exc:
        raise NotFoundError(f"Asset {raw.strip()} not found") from exc
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc


def _canonical_setting_value(session: Session, key: str, value: str) -> str:
    if key != BASE_ASSET_ID_KEY:
        return value
    asset_id = _parse_base_asset_id(value)
    load_asset(
        session,
        asset_id,
        allow_unknown=False,
        unknown_error="base_asset_id cannot be the system unknown placeholder asset",
    )
    return str(asset_id)


def find_base_asset_id(session: Session) -> int | None:
    """Return the stored base reporting asset ID, or None when unset."""
    value = session.scalar(select(AppSetting.value).where(AppSetting.key == BASE_ASSET_ID_KEY))
    return _parse_base_asset_id(value) if value is not None else None


def get_base_asset_id(session: Session, *, explicit_field: str = "quote_asset_id") -> int:
    """Return the configured base reporting asset ID; DomainValidationError when unset."""
    asset_id = find_base_asset_id(session)
    if asset_id is None:
        raise DomainValidationError(
            f"{BASE_ASSET_ID_KEY} is not configured; set it or pass {explicit_field} explicitly"
        )
    return asset_id


def upsert_setting(
    session: Session, *, key: str, value: str, actor: str = "user", reason: str = "Update setting"
) -> SettingOut:
    clean_key = key.strip()
    if not clean_key:
        raise ValueError("Setting key cannot be empty")
    next_value = _canonical_setting_value(session, clean_key, value)
    existing = session.get(AppSetting, clean_key)
    if existing is not None and existing.value == next_value:
        return SettingOut(key=clean_key, value=next_value)
    with ledger_commit(session, actor=actor, reason=reason, metadata={"setting_key": clean_key}):
        # Another request may have created the setting since the check above.
        existing = session.get(AppSetting, clean_key, populate_existing=True)
        if existing is None:
            session.add(AppSetting(key=clean_key, value=next_value))
        else:
            existing.value = next_value
    return SettingOut(key=clean_key, value=next_value)


def list_ledger_commits(
    session: Session, *, limit: int = 25, table_name: str | None = None
) -> list[LedgerCommitOut]:
    commits = session.scalars(
        select(LedgerCommit).order_by(desc(LedgerCommit.id)).limit(limit)
    ).all()
    if not commits:
        return []
    commit_ids = [c.id for c in commits]
    stmt = select(LedgerPatch).where(LedgerPatch.commit_id.in_(commit_ids)).order_by(LedgerPatch.id)
    if table_name:
        stmt = stmt.where(LedgerPatch.table_name == table_name)
    patches = session.scalars(stmt).all()

    by_commit: dict[int, list[LedgerPatchOut]] = defaultdict(list)
    for p in patches:
        raw_diff = compute_patch_diff(p.before_json, p.after_json)
        by_commit[p.commit_id].append(
            LedgerPatchOut(
                id=p.id,
                table_name=p.table_name,
                row_pk=p.row_pk,
                op=cast(Literal["insert", "update", "delete"], p.op),
                diff={
                    k: PatchFieldDiffOut(old=v["old"], new=v["new"]) for k, v in raw_diff.items()
                },
            )
        )

    out: list[LedgerCommitOut] = []
    for c in commits:
        c_patches = by_commit.get(c.id, [])
        if table_name and not c_patches:
            continue
        out.append(
            LedgerCommitOut(
                id=c.id,
                parent_id=c.parent_id,
                created_at=c.created_at,
                actor=c.actor,
                reason=c.reason,
                patch_count=len(c_patches),
                patches=c_patches,
            )
        )
    return out
