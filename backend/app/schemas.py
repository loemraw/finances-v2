"""Pydantic v2 API contracts exported via OpenAPI."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from .money import canonicalize_quantity
from .validation import (
    normalize_optional_currency,
    normalize_optional_symbol,
    normalize_optional_text,
    normalize_reason,
    normalize_required_text,
    normalize_utc_timestamp,
    validate_valuation_pair,
)


def _validate_name(value: str) -> str:
    return normalize_required_text(value, field="name", max_length=120)


def _validate_optional_institution(value: str | None) -> str | None:
    return normalize_optional_text(value, field="institution_name", max_length=120)


def _validate_optional_mask(value: str | None) -> str | None:
    return normalize_optional_text(value, field="mask", max_length=16)


def _validate_optional_notes(value: str | None) -> str | None:
    return normalize_optional_text(value, field="notes", max_length=2000)


def _validate_optional_snapshot_note(value: str | None) -> str | None:
    return normalize_optional_text(value, field="note", max_length=500)


def _validate_optional_as_of(value: str | None) -> str | None:
    if value is None:
        return None
    return normalize_utc_timestamp(value, field="as_of")


NameStr = Annotated[StrictStr, AfterValidator(_validate_name)]
ReasonStr = Annotated[StrictStr, AfterValidator(normalize_reason)]
QuantityStr = Annotated[StrictStr, AfterValidator(canonicalize_quantity)]
OptionalSymbolStr = Annotated[StrictStr | None, AfterValidator(normalize_optional_symbol)]
OptionalInstitutionStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_institution)]
OptionalMaskStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_mask)]
OptionalNotesStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_notes)]
OptionalSnapshotNoteStr = Annotated[
    StrictStr | None, AfterValidator(_validate_optional_snapshot_note)
]
OptionalCurrencyStr = Annotated[StrictStr | None, AfterValidator(normalize_optional_currency)]
OptionalUtcTimestampStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_as_of)]

AccountStatus = Literal["active", "archived"]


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


class AssetOut(BaseModel):
    id: int
    name: str
    symbol: str | None
    notes: str | None
    created_at: str
    updated_at: str


class AssetCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr
    symbol: OptionalSymbolStr = None
    notes: OptionalNotesStr = None
    reason: ReasonStr = "Create asset"


class AssetUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr | None = None
    symbol: OptionalSymbolStr = None
    notes: OptionalNotesStr = None
    reason: ReasonStr = "Update asset"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> AssetUpdateIn:
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        return self


class HoldingSnapshotOut(BaseModel):
    id: int
    holding_id: int
    quantity: str
    market_value_cents: int | None
    valuation_currency: str | None
    as_of: str
    source: str
    note: str | None
    created_at: str


class HoldingSnapshotCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: QuantityStr
    market_value_cents: StrictInt | None = None
    valuation_currency: OptionalCurrencyStr = None
    as_of: OptionalUtcTimestampStr = None
    note: OptionalSnapshotNoteStr = None
    reason: ReasonStr = "Record holding snapshot"

    @model_validator(mode="after")
    def _validate_valuation(self) -> HoldingSnapshotCreateIn:
        self.market_value_cents, self.valuation_currency = validate_valuation_pair(
            self.market_value_cents, self.valuation_currency
        )
        return self


class HoldingOut(BaseModel):
    id: int
    account_id: int
    asset: AssetOut
    source: str
    quantity: str
    market_value_cents: int | None
    valuation_currency: str | None
    as_of: str | None
    notes: str | None
    created_at: str
    updated_at: str


class InitialHoldingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: StrictInt
    quantity: QuantityStr
    market_value_cents: StrictInt | None = None
    valuation_currency: OptionalCurrencyStr = None
    as_of: OptionalUtcTimestampStr = None
    notes: OptionalNotesStr = None
    note: OptionalSnapshotNoteStr = None

    @model_validator(mode="after")
    def _validate_valuation(self) -> InitialHoldingIn:
        self.market_value_cents, self.valuation_currency = validate_valuation_pair(
            self.market_value_cents, self.valuation_currency
        )
        return self


class HoldingCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: StrictInt
    quantity: QuantityStr
    market_value_cents: StrictInt | None = None
    valuation_currency: OptionalCurrencyStr = None
    as_of: OptionalUtcTimestampStr = None
    notes: OptionalNotesStr = None
    note: OptionalSnapshotNoteStr = None
    reason: ReasonStr = "Add account holding"

    @model_validator(mode="after")
    def _validate_valuation(self) -> HoldingCreateIn:
        self.market_value_cents, self.valuation_currency = validate_valuation_pair(
            self.market_value_cents, self.valuation_currency
        )
        return self


class HoldingUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: OptionalNotesStr = None
    reason: ReasonStr = "Update holding"


class AccountOut(BaseModel):
    id: int
    name: str
    source: str
    institution_name: str | None
    mask: str | None
    status: AccountStatus
    archived_at: str | None
    include_in_net_worth: bool
    notes: str | None
    created_at: str
    updated_at: str
    holdings: list[HoldingOut]


class AccountCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr
    institution_name: OptionalInstitutionStr = None
    mask: OptionalMaskStr = None
    include_in_net_worth: StrictBool = True
    notes: OptionalNotesStr = None
    initial_holdings: list[InitialHoldingIn] = Field(default_factory=list)
    reason: ReasonStr = "Create manual account"

    @model_validator(mode="after")
    def _validate_unique_initial_assets(self) -> AccountCreateIn:
        seen: set[int] = set()
        for item in self.initial_holdings:
            if item.asset_id in seen:
                raise ValueError(f"Duplicate asset_id {item.asset_id} in initial_holdings")
            seen.add(item.asset_id)
        return self


class AccountUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr | None = None
    institution_name: OptionalInstitutionStr = None
    mask: OptionalMaskStr = None
    include_in_net_worth: StrictBool | None = None
    notes: OptionalNotesStr = None
    status: AccountStatus | None = None
    reason: ReasonStr = "Update account"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> AccountUpdateIn:
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "include_in_net_worth" in self.model_fields_set and self.include_in_net_worth is None:
            raise ValueError("include_in_net_worth cannot be null")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self
