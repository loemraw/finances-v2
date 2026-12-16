"""Pydantic v2 API contracts exported via OpenAPI."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class HealthOut(BaseModel):
    status: Literal["ok"]
    version: str
    head_commit_id: int | None
    commit_count: int


class SettingOut(BaseModel):
    key: str
    value: str


class SettingUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=256)
    reason: str = Field(default="Update setting", min_length=1, max_length=200)


class PatchFieldDiffOut(BaseModel):
    old: Any
    new: Any


class LedgerPatchOut(BaseModel):
    id: int
    table_name: str
    row_pk: str
    op: Literal["insert", "update", "delete"]
    diff: dict[str, PatchFieldDiffOut]


class LedgerCommitOut(BaseModel):
    id: int
    parent_id: int | None
    created_at: str
    actor: str
    reason: str
    patch_count: int
    patches: list[LedgerPatchOut]
