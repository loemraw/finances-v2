"""Pydantic v2 API contracts exported via OpenAPI."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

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
    normalize_iso_date,
    normalize_optional_currency,
    normalize_optional_symbol,
    normalize_optional_text,
    normalize_reason,
    normalize_required_currency,
    normalize_required_text,
    normalize_utc_timestamp,
    validate_int64,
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


def _validate_int64(value: int) -> int:
    return validate_int64(value)


def _validate_category_name(value: str) -> str:
    return normalize_required_text(value, field="name", max_length=80)


def _validate_tag_name(value: str) -> str:
    return normalize_required_text(value, field="name", max_length=50)


def _validate_iso_date(value: str) -> str:
    return normalize_iso_date(value, field="date")


def _validate_required_currency(value: str) -> str:
    return normalize_required_currency(value, field="currency")


def _validate_optional_counterpart_currency(value: str | None) -> str | None:
    return normalize_optional_currency(value, field="counterpart_currency")


def _validate_optional_payee(value: str | None) -> str | None:
    return normalize_optional_text(value, field="payee", max_length=160)


def _validate_optional_tx_note(value: str | None) -> str | None:
    return normalize_optional_text(value, field="note", max_length=2000)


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

Int64 = Annotated[StrictInt, AfterValidator(_validate_int64)]
CategoryNameStr = Annotated[StrictStr, AfterValidator(_validate_category_name)]
TagNameStr = Annotated[StrictStr, AfterValidator(_validate_tag_name)]
DateStr = Annotated[StrictStr, AfterValidator(_validate_iso_date)]
CurrencyStr = Annotated[StrictStr, AfterValidator(_validate_required_currency)]
OptionalCounterpartCurrencyStr = Annotated[
    StrictStr | None, AfterValidator(_validate_optional_counterpart_currency)
]
OptionalPayeeStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_payee)]
OptionalTxNoteStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_tx_note)]

AccountStatus = Literal["active", "archived"]
EntityStatus = Literal["active", "archived"]
CategoryGroupKind = Literal["expense", "income"]
TransactionStatus = Literal["pending", "cleared", "reconciled"]
TransactionView = Literal["leaf", "top_level"]
TagMatchMode = Literal["all", "any"]
TransferStatusFilter = Literal["none", "unlinked", "paired", "any_transfer"]
TransactionSort = Literal["date_desc", "date_asc", "amount_desc", "amount_asc"]
BulkTransactionAction = Literal[
    "set_category",
    "add_tags",
    "remove_tags",
    "set_reviewed",
    "set_status",
    "soft_delete",
]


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
    def _validate_valuation(self) -> Self:
        self.market_value_cents, self.valuation_currency = validate_valuation_pair(
            self.market_value_cents, self.valuation_currency
        )
        return self


class HoldingCreateIn(InitialHoldingIn):
    reason: ReasonStr = "Add account holding"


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


class CategoryOut(BaseModel):
    id: int
    group_id: int
    group_name: str
    group_kind: CategoryGroupKind
    name: str
    exclude_from_totals: bool
    sort_order: int
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str


class CategoryGroupOut(BaseModel):
    id: int
    name: str
    kind: CategoryGroupKind
    sort_order: int
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str
    categories: list[CategoryOut]


class CategoryGroupCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryNameStr
    kind: CategoryGroupKind
    sort_order: Int64 = 0
    reason: ReasonStr = "Create category group"


class CategoryGroupUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryNameStr | None = None
    kind: CategoryGroupKind | None = None
    sort_order: Int64 | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update category group"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> CategoryGroupUpdateIn:
        for field_name in ("name", "kind", "sort_order", "status"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class CategoryCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: StrictInt
    name: CategoryNameStr
    exclude_from_totals: StrictBool = False
    sort_order: Int64 = 0
    reason: ReasonStr = "Create category"


class CategoryUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: StrictInt | None = None
    name: CategoryNameStr | None = None
    exclude_from_totals: StrictBool | None = None
    sort_order: Int64 | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update category"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> CategoryUpdateIn:
        for field_name in ("group_id", "name", "exclude_from_totals", "sort_order", "status"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class TagOut(BaseModel):
    id: int
    name: str
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str


class TagCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TagNameStr
    reason: ReasonStr = "Create tag"


class TagUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TagNameStr | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update tag"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> TagUpdateIn:
        for field_name in ("name", "status"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class TransferCounterpartOut(BaseModel):
    transaction_id: int
    account_id: int
    account_name: str
    amount_cents: int
    currency: str
    date: str


class TransactionSplitOut(BaseModel):
    id: int
    account_id: int
    account_name: str
    parent_transaction_id: int | None
    is_split_parent: bool
    date: str
    amount_cents: int
    currency: str
    payee: str | None
    note: str | None
    category_id: int | None
    category: CategoryOut | None
    status: TransactionStatus
    reviewed: bool
    is_transfer: bool
    transfer_transaction_id: int | None
    transfer_counterpart: TransferCounterpartOut | None
    source: str
    deleted_at: str | None
    created_at: str
    updated_at: str
    tags: list[TagOut]


class TransactionOut(TransactionSplitOut):
    splits: list[TransactionSplitOut]


class CurrencyTotalsOut(BaseModel):
    net_cents: int
    inflow_cents: int
    outflow_cents: int
    excluded_net_cents: int


class TransactionListOut(BaseModel):
    items: list[TransactionOut]
    total_count: int
    limit: int
    offset: int
    totals_by_currency: dict[str, CurrencyTotalsOut]


class TransactionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: StrictInt
    date: DateStr
    amount_cents: Int64
    currency: CurrencyStr = "USD"
    payee: OptionalPayeeStr = None
    note: OptionalTxNoteStr = None
    category_id: StrictInt | None = None
    status: TransactionStatus = "cleared"
    reviewed: StrictBool = False
    is_transfer: StrictBool = False
    transfer_account_id: StrictInt | None = None
    counterpart_amount_cents: Int64 | None = None
    counterpart_currency: OptionalCounterpartCurrencyStr = None
    tag_ids: list[StrictInt] = Field(default_factory=list)
    reason: ReasonStr = "Create transaction"

    @model_validator(mode="after")
    def _validate_transaction_invariants(self) -> TransactionCreateIn:
        if len(set(self.tag_ids)) != len(self.tag_ids):
            raise ValueError("Duplicate tag_ids are not allowed")

        if self.transfer_account_id is not None:
            if "is_transfer" in self.model_fields_set and not self.is_transfer:
                raise ValueError("transfer_account_id cannot be used with is_transfer=false")
            if self.category_id is not None:
                raise ValueError("Transfers cannot have a category_id")
            if self.transfer_account_id == self.account_id:
                raise ValueError("transfer_account_id must differ from account_id")
            if self.amount_cents == 0:
                raise ValueError("Paired transfer amount_cents must be non-zero")
            cp_currency = self.counterpart_currency or self.currency
            if cp_currency != self.currency and self.counterpart_amount_cents is None:
                raise ValueError(
                    "counterpart_amount_cents is required for cross-currency transfers"
                )
            cp_amount = (
                self.counterpart_amount_cents
                if self.counterpart_amount_cents is not None
                else -self.amount_cents
            )
            validate_int64(cp_amount, field="counterpart_amount_cents")
            if self.amount_cents * cp_amount >= 0:
                raise ValueError(
                    "Paired transfer amounts must have strictly opposite non-zero signs"
                )
            if cp_currency == self.currency and cp_amount != -self.amount_cents:
                raise ValueError("Same-currency paired transfer amounts must be exact opposites")
        else:
            if self.counterpart_amount_cents is not None or self.counterpart_currency is not None:
                raise ValueError(
                    "counterpart_amount_cents and counterpart_currency require transfer_account_id"
                )
            if self.is_transfer and self.category_id is not None:
                raise ValueError("Transfers cannot have a category_id")

        return self


class TransactionUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: StrictInt | None = None
    date: DateStr | None = None
    amount_cents: Int64 | None = None
    currency: CurrencyStr | None = None
    payee: OptionalPayeeStr = None
    note: OptionalTxNoteStr = None
    category_id: StrictInt | None = None
    status: TransactionStatus | None = None
    reviewed: StrictBool | None = None
    is_transfer: StrictBool | None = None
    tag_ids: list[StrictInt] | None = None
    reason: ReasonStr = "Update transaction"

    @model_validator(mode="after")
    def _validate_patch_fields(self) -> TransactionUpdateIn:
        for field_name in (
            "account_id",
            "date",
            "amount_cents",
            "currency",
            "status",
            "reviewed",
            "is_transfer",
            "tag_ids",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        if self.tag_ids is not None and len(set(self.tag_ids)) != len(self.tag_ids):
            raise ValueError("Duplicate tag_ids are not allowed")
        return self


class TransactionRestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: ReasonStr = "Restore transaction"


class TransactionTagsAddIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag_ids: list[StrictInt]
    reason: ReasonStr = "Add transaction tags"

    @model_validator(mode="after")
    def _validate_tag_ids(self) -> TransactionTagsAddIn:
        if not self.tag_ids:
            raise ValueError("tag_ids must not be empty")
        if len(set(self.tag_ids)) != len(self.tag_ids):
            raise ValueError("Duplicate tag_ids are not allowed")
        return self


class SplitLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: StrictInt | None = None
    amount_cents: Int64
    category_id: StrictInt | None = None
    payee: OptionalPayeeStr = None
    note: OptionalTxNoteStr = None
    reviewed: StrictBool | None = None
    is_transfer: StrictBool = False
    tag_ids: list[StrictInt] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_split_line(self) -> SplitLineIn:
        if "reviewed" in self.model_fields_set and self.reviewed is None:
            raise ValueError("reviewed cannot be null")
        if self.amount_cents == 0:
            raise ValueError("Split line amount_cents must be non-zero")
        if len(set(self.tag_ids)) != len(self.tag_ids):
            raise ValueError("Duplicate tag_ids are not allowed in a split line")
        if self.is_transfer and self.category_id is not None:
            raise ValueError("Transfer split line cannot have a category_id")
        return self


class TransactionSplitsReplaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    splits: list[SplitLineIn]
    reason: ReasonStr = "Split transaction"

    @model_validator(mode="after")
    def _validate_splits(self) -> TransactionSplitsReplaceIn:
        if len(self.splits) < 2:
            raise ValueError("A split transaction must have at least 2 split lines")
        seen_ids: set[int] = set()
        for line in self.splits:
            if line.id is not None:
                if line.id in seen_ids:
                    raise ValueError(f"Duplicate split child id {line.id}")
                seen_ids.add(line.id)
        return self


class TransactionUnsplitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: StrictInt | None = None
    note: OptionalTxNoteStr = None
    tag_ids: list[StrictInt] | None = None
    reason: ReasonStr = "Unsplit transaction"

    @model_validator(mode="after")
    def _validate_unsplit(self) -> TransactionUnsplitIn:
        if "tag_ids" in self.model_fields_set:
            if self.tag_ids is None:
                raise ValueError("tag_ids cannot be null")
            if len(set(self.tag_ids)) != len(self.tag_ids):
                raise ValueError("Duplicate tag_ids are not allowed")
        return self


class TransferLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    counterpart_transaction_id: StrictInt
    reason: ReasonStr = "Link transfer"


class BulkTransactionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_ids: list[StrictInt]
    action: BulkTransactionAction
    category_id: StrictInt | None = None
    tag_ids: list[StrictInt] | None = None
    reviewed: StrictBool | None = None
    status: TransactionStatus | None = None
    reason: ReasonStr = "Bulk update transactions"

    @model_validator(mode="after")
    def _validate_bulk_request(self) -> BulkTransactionIn:
        if not self.transaction_ids or len(self.transaction_ids) > 500:
            raise ValueError("transaction_ids must contain between 1 and 500 items")
        if len(set(self.transaction_ids)) != len(self.transaction_ids):
            raise ValueError("Duplicate transaction_ids are not allowed")

        action_fields = {"category_id", "tag_ids", "reviewed", "status"}
        provided_action_fields = self.model_fields_set & action_fields

        if self.action == "set_category":
            if provided_action_fields != {"category_id"}:
                raise ValueError("set_category requires only category_id")
        elif self.action in ("add_tags", "remove_tags"):
            if provided_action_fields != {"tag_ids"} or self.tag_ids is None:
                raise ValueError(f"{self.action} requires only non-null tag_ids")
            if not self.tag_ids:
                raise ValueError("tag_ids must not be empty")
            if len(set(self.tag_ids)) != len(self.tag_ids):
                raise ValueError("Duplicate tag_ids are not allowed")
        elif self.action == "set_reviewed":
            if provided_action_fields != {"reviewed"} or self.reviewed is None:
                raise ValueError("set_reviewed requires only non-null reviewed")
        elif self.action == "set_status":
            if provided_action_fields != {"status"} or self.status is None:
                raise ValueError("set_status requires only non-null status")
        elif self.action == "soft_delete" and provided_action_fields:
            raise ValueError("soft_delete does not accept action-specific fields")

        return self


class BulkTransactionResultOut(BaseModel):
    commit_id: int | None
    affected_count: int
    transaction_ids: list[int]


class HistoryFieldChangeOut(BaseModel):
    old: Any
    new: Any
    old_label: str | None
    new_label: str | None


class TransactionFieldHistoryChangeOut(BaseModel):
    kind: Literal["transaction"] = "transaction"
    target_transaction_id: int
    is_split_child: bool
    op: Literal["insert", "update", "delete"]
    fields: dict[str, HistoryFieldChangeOut]


class TransactionTagHistoryChangeOut(BaseModel):
    kind: Literal["tag"] = "tag"
    target_transaction_id: int
    is_split_child: bool
    op: Literal["added", "removed"]
    tag_id: int
    tag_name: str


TransactionHistoryChangeOut = Annotated[
    TransactionFieldHistoryChangeOut | TransactionTagHistoryChangeOut,
    Field(discriminator="kind"),
]


class TransactionHistoryEntryOut(BaseModel):
    commit_id: int
    parent_commit_id: int | None
    created_at: str
    actor: str
    reason: str
    changes: list[TransactionHistoryChangeOut]
