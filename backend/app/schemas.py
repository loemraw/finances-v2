"""Pydantic v2 API contracts exported via OpenAPI."""

from __future__ import annotations

from decimal import Decimal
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

from .money import (
    DECIMAL_SCALE,
    amount_sign,
    amount_to_scaled_int,
    canonicalize_amount,
    canonicalize_quantity,
    canonicalize_rate,
    negate_amount,
)
from .validation import (
    normalize_iso_date,
    normalize_optional_symbol,
    normalize_optional_text,
    normalize_reason,
    normalize_required_text,
    normalize_utc_timestamp,
    validate_int64,
)


def _validate_name(value: str) -> str:
    return normalize_required_text(value, field="name", max_length=120)


def _validate_optional_institution(value: str | None) -> str | None:
    return normalize_optional_text(value, field="institution_name", max_length=120)


def _validate_optional_mask(value: str | None) -> str | None:
    return normalize_optional_text(value, field="mask", max_length=16)


def _validate_optional_notes(value: str | None) -> str | None:
    return normalize_optional_text(value, field="notes", max_length=2000)


def _validate_optional_short_note(value: str | None) -> str | None:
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


def _validate_amount(value: str) -> str:
    return canonicalize_amount(value, field="amount")


def _validate_percent(value: str) -> str:
    return canonicalize_amount(value, field="percent")


def _validate_optional_counterpart_amount(value: str | None) -> str | None:
    if value is None:
        return None
    return canonicalize_amount(value, field="counterpart_amount")


def _validate_optional_payee(value: str | None) -> str | None:
    return normalize_optional_text(value, field="payee", max_length=160)


def _validate_optional_tx_note(value: str | None) -> str | None:
    return normalize_optional_text(value, field="note", max_length=2000)


NameStr = Annotated[StrictStr, AfterValidator(_validate_name)]
ReasonStr = Annotated[StrictStr, AfterValidator(normalize_reason)]
QuantityStr = Annotated[StrictStr, AfterValidator(canonicalize_quantity)]
RateStr = Annotated[StrictStr, AfterValidator(canonicalize_rate)]
OptionalSymbolStr = Annotated[StrictStr | None, AfterValidator(normalize_optional_symbol)]
OptionalInstitutionStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_institution)]
OptionalMaskStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_mask)]
OptionalNotesStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_notes)]
OptionalShortNoteStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_short_note)]
OptionalUtcTimestampStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_as_of)]

Int64 = Annotated[StrictInt, AfterValidator(_validate_int64)]
CategoryNameStr = Annotated[StrictStr, AfterValidator(_validate_category_name)]
TagNameStr = Annotated[StrictStr, AfterValidator(_validate_tag_name)]
DateStr = Annotated[StrictStr, AfterValidator(_validate_iso_date)]
AmountStr = Annotated[StrictStr, AfterValidator(_validate_amount)]
PercentStr = Annotated[StrictStr, AfterValidator(_validate_percent)]
OptionalCounterpartAmountStr = Annotated[
    StrictStr | None, AfterValidator(_validate_optional_counterpart_amount)
]
OptionalPayeeStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_payee)]
OptionalTxNoteStr = Annotated[StrictStr | None, AfterValidator(_validate_optional_tx_note)]

AccountStatus = Literal["active", "archived"]
EntityStatus = Literal["active", "archived"]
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
    is_unknown: bool
    notes: str | None
    created_at: str
    updated_at: str


class UnknownAssetEnsureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: ReasonStr = "Ensure unknown currency asset"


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


class AssetRateOut(BaseModel):
    id: int
    asset_id: int
    quote_asset_id: int
    rate: str
    as_of: str
    source: str
    note: str | None
    created_at: str


class AssetRateCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rate: RateStr
    quote_asset_id: StrictInt | None = None
    as_of: OptionalUtcTimestampStr = None
    note: OptionalShortNoteStr = None
    reason: ReasonStr = "Record asset rate"


class EffectiveAssetRateOut(BaseModel):
    asset_id: int
    quote_asset_id: int
    rate: str | None
    as_of: str | None
    source: str | None
    is_identity: bool


class HoldingSnapshotOut(BaseModel):
    id: int
    holding_id: int
    quantity: str
    as_of: str
    source: str
    note: str | None
    created_at: str


class HoldingSnapshotCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: QuantityStr
    as_of: OptionalUtcTimestampStr = None
    note: OptionalShortNoteStr = None
    reason: ReasonStr = "Record holding snapshot"


class HoldingOut(BaseModel):
    id: int
    account_id: int
    asset: AssetOut
    source: str
    quantity: str
    as_of: str | None
    notes: str | None
    created_at: str
    updated_at: str


class InitialHoldingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: StrictInt
    quantity: QuantityStr
    as_of: OptionalUtcTimestampStr = None
    notes: OptionalNotesStr = None
    note: OptionalShortNoteStr = None


class HoldingCreateIn(InitialHoldingIn):
    reason: ReasonStr = "Add account holding"


class HoldingUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: StrictInt | None = None
    notes: OptionalNotesStr = None
    reason: ReasonStr = "Update holding"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> HoldingUpdateIn:
        if "asset_id" in self.model_fields_set and self.asset_id is None:
            raise ValueError("asset_id cannot be null")
        return self


class AccountOut(BaseModel):
    id: int
    name: str
    source: str
    institution_name: str | None
    mask: str | None
    status: AccountStatus
    archived_at: str | None
    notes: str | None
    created_at: str
    updated_at: str
    holdings: list[HoldingOut]


class AccountCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr
    institution_name: OptionalInstitutionStr = None
    mask: OptionalMaskStr = None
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
    notes: OptionalNotesStr = None
    status: AccountStatus | None = None
    reason: ReasonStr = "Update account"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> AccountUpdateIn:
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class ValuationTotalOut(BaseModel):
    valued_total: str
    is_valuation_complete: bool
    missing_rate_asset_ids: list[int]
    unknown_asset_ids: list[int]


class HoldingValuationOut(BaseModel):
    holding_id: int
    asset_id: int
    rate: str | None
    rate_as_of: str | None
    value: str | None


class AccountValuationOut(ValuationTotalOut):
    account_id: int
    as_of: str | None
    holdings: list[HoldingValuationOut]


class InstitutionValuationOut(ValuationTotalOut):
    institution_name: str | None


class AccountsValuationOut(ValuationTotalOut):
    quote_asset_id: int
    institutions: list[InstitutionValuationOut]
    accounts: list[AccountValuationOut]


class CategoryOut(BaseModel):
    id: int
    group_id: int
    group_name: str
    name: str
    sort_order: int
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str


class CategoryGroupOut(BaseModel):
    id: int
    name: str
    sort_order: int
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str
    categories: list[CategoryOut]


class CategoryGroupCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryNameStr
    sort_order: Int64 = 0
    reason: ReasonStr = "Create category group"


class CategoryGroupUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CategoryNameStr | None = None
    sort_order: Int64 | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update category group"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> CategoryGroupUpdateIn:
        for field_name in ("name", "sort_order", "status"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class CategoryCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: StrictInt
    name: CategoryNameStr
    sort_order: Int64 = 0
    reason: ReasonStr = "Create category"


class CategoryUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: StrictInt | None = None
    name: CategoryNameStr | None = None
    sort_order: Int64 | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update category"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> CategoryUpdateIn:
        for field_name in ("group_id", "name", "sort_order", "status"):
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
    asset_id: int
    asset: AssetOut
    amount: str
    date: str


class TransactionSplitOut(BaseModel):
    id: int
    account_id: int
    account_name: str
    parent_transaction_id: int | None
    is_split_parent: bool
    date: str
    asset_id: int
    asset: AssetOut
    amount: str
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


class AssetTotalsOut(BaseModel):
    asset_id: int
    asset: AssetOut
    net: str
    inflow: str
    outflow: str
    transfer_net: str


class TransactionListOut(BaseModel):
    items: list[TransactionOut]
    total_count: int
    limit: int
    offset: int
    totals_by_asset: list[AssetTotalsOut]


class TransactionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: StrictInt
    date: DateStr
    asset_id: StrictInt | None = None
    amount: AmountStr
    payee: OptionalPayeeStr = None
    note: OptionalTxNoteStr = None
    category_id: StrictInt | None = None
    status: TransactionStatus = "cleared"
    reviewed: StrictBool = False
    is_transfer: StrictBool = False
    transfer_account_id: StrictInt | None = None
    counterpart_asset_id: StrictInt | None = None
    counterpart_amount: OptionalCounterpartAmountStr = None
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
            primary_sign = amount_sign(self.amount)
            if primary_sign == 0:
                raise ValueError("Paired transfer amount must be non-zero")
            if self.counterpart_amount is not None:
                cp_sign = amount_sign(self.counterpart_amount)
                if cp_sign == 0 or primary_sign * cp_sign >= 0:
                    raise ValueError(
                        "Paired transfer amounts must have strictly opposite non-zero signs"
                    )
                definitely_same_asset = self.counterpart_asset_id is None or (
                    self.asset_id is not None and self.counterpart_asset_id == self.asset_id
                )
                if definitely_same_asset and self.counterpart_amount != negate_amount(self.amount):
                    raise ValueError("Same-asset paired transfer amounts must be exact opposites")
        else:
            if self.counterpart_amount is not None or self.counterpart_asset_id is not None:
                raise ValueError(
                    "counterpart_amount and counterpart_asset_id require transfer_account_id"
                )
            if self.is_transfer and self.category_id is not None:
                raise ValueError("Transfers cannot have a category_id")

        return self


class TransactionUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: StrictInt | None = None
    date: DateStr | None = None
    asset_id: StrictInt | None = None
    amount: AmountStr | None = None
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
            "asset_id",
            "amount",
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
    amount: AmountStr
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
        if amount_sign(self.amount) == 0:
            raise ValueError("Split line amount must be non-zero")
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


class AllocationNodeCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr
    notes: OptionalNotesStr = None
    sort_order: Int64 = 0
    reason: ReasonStr = "Create allocation node"


class AllocationNodeUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr | None = None
    notes: OptionalNotesStr = None
    sort_order: Int64 | None = None
    status: EntityStatus | None = None
    reason: ReasonStr = "Update allocation node"

    @model_validator(mode="after")
    def _reject_null_non_nullable(self) -> AllocationNodeUpdateIn:
        for field in ("name", "sort_order", "status"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class FundOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    notes: str | None
    sort_order: int
    status: EntityStatus
    archived_at: str | None
    created_at: str
    updated_at: str


class AllocationPoolOut(FundOut):
    pass


class FundAccountSettingOut(BaseModel):
    account_id: int
    account_name: str
    included: bool


class FundAccountSettingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    included: StrictBool
    reason: ReasonStr = "Update Funds inclusion"


RuleKind = Literal["asset", "fixed", "percent", "remainder"]


class AllocationRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_pool_id: StrictInt | None = None
    target_fund_id: StrictInt | None = None
    rule_kind: RuleKind
    asset_id: StrictInt | None = None
    quantity: QuantityStr | None = None
    percent: PercentStr | None = None
    note: OptionalShortNoteStr = None

    @model_validator(mode="after")
    def _check_payload(self) -> AllocationRuleIn:
        if (self.target_pool_id is None) == (self.target_fund_id is None):
            raise ValueError("Specify exactly one target")
        if (self.asset_id is not None) != (self.rule_kind in ("asset", "fixed")):
            raise ValueError("Only asset and fixed rules require asset_id")
        if (self.quantity is not None) != (self.rule_kind == "fixed"):
            raise ValueError("Only fixed rules require quantity")
        if self.quantity is not None and amount_sign(self.quantity) != 1:
            raise ValueError("quantity must be positive")
        if (self.percent is not None) != (self.rule_kind == "percent"):
            raise ValueError("Only percent rules require percent")
        if self.percent is not None and not 0 < Decimal(self.percent) <= 100:
            raise ValueError("percent must be positive and at most 100")
        return self


class AllocationRulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[AllocationRuleIn]
    reason: ReasonStr = "Replace allocation rules"

    @model_validator(mode="after")
    def _check_split(self) -> AllocationRulesIn:
        kinds = [rule.rule_kind for rule in self.rules]
        if len(set(kinds) - {"remainder"}) > 1 or kinds.count("remainder") > 1:
            raise ValueError("Use one split mode and at most one remainder")
        assets = [r.asset_id for r in self.rules if r.rule_kind == "asset"]
        if len(assets) != len(set(assets)):
            raise ValueError("Duplicate asset rule")
        total = sum(amount_to_scaled_int(r.percent) for r in self.rules if r.percent)
        if total > 100 * DECIMAL_SCALE or (total == 100 * DECIMAL_SCALE and "remainder" in kinds):
            raise ValueError("Invalid percentage total or redundant remainder")
        return self


class AllocationEdgeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_account_id: int | None
    source_pool_id: int | None
    target_pool_id: int | None
    target_fund_id: int | None
    rule_kind: RuleKind
    asset_id: int | None
    quantity: str | None
    percent: str | None
    priority: int | None
    note: str | None
    created_at: str
    updated_at: str


class BasketOut(BaseModel):
    holdings: dict[int, str]
    valued_total: str
    is_valuation_complete: bool
    missing_rate_asset_ids: list[int]
    unknown_asset_ids: list[int]


class EvaluatedNodeOut(BasketOut):
    id: int


class EvaluatedEdgeOut(EvaluatedNodeOut):
    shortfall_quantity: str | None


class UnallocatedSourceOut(BaseModel):
    source_account_id: int | None
    source_pool_id: int | None
    holdings: dict[int, str]


class UnallocatedOut(BasketOut):
    sources: list[UnallocatedSourceOut]


class AllocationWarningOut(BaseModel):
    code: Literal["fixed_claim_shortfall"]
    edge_id: int


class FundGraphEvaluationOut(BaseModel):
    quote_asset_id: int
    accounts: list[EvaluatedNodeOut]
    pools: list[EvaluatedNodeOut]
    funds: list[EvaluatedNodeOut]
    edges: list[EvaluatedEdgeOut]
    unallocated: UnallocatedOut
    warnings: list[AllocationWarningOut]


PlaidProduct = Literal["transactions", "investments", "liabilities", "auth"]
PlaidItemStatus = Literal["active", "login_required", "error", "disconnected"]
PlaidSyncStatus = Literal["ok", "login_required", "error", "skipped"]

DEFAULT_PLAID_PRODUCTS: tuple[PlaidProduct, ...] = ("transactions",)


def _dedupe_products(values: list[PlaidProduct]) -> list[PlaidProduct]:
    return list(dict.fromkeys(values))


def _validate_optional_redirect_uri(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("redirect_uri must not be blank")
    if len(cleaned) > 2048:
        raise ValueError("redirect_uri must be at most 2048 characters")
    return cleaned


def _validate_public_token(value: str) -> str:
    return normalize_required_text(value, field="public_token", max_length=512)


def _validate_optional_institution_id(value: str | None) -> str | None:
    return normalize_optional_text(value, field="institution_id", max_length=128)


OptionalRedirectUriStr = Annotated[
    StrictStr | None, AfterValidator(_validate_optional_redirect_uri)
]
PublicTokenStr = Annotated[StrictStr, AfterValidator(_validate_public_token)]
OptionalInstitutionIdStr = Annotated[
    StrictStr | None, AfterValidator(_validate_optional_institution_id)
]


class PlaidStatusOut(BaseModel):
    configured: bool
    environment_url: str
    redirect_uri_configured: bool
    item_count: int
    active_item_count: int
    login_required_count: int
    error_count: int
    disconnected_count: int


class PlaidLinkTokenCreateIn(BaseModel):
    """Omit item_id to link a new Item; set it to open Link in update mode for that Item."""

    model_config = ConfigDict(extra="forbid")

    item_id: StrictInt | None = None
    products: list[PlaidProduct] | None = Field(default=None, min_length=1)
    optional_products: list[PlaidProduct] | None = None
    redirect_uri: OptionalRedirectUriStr = None
    account_selection_enabled: StrictBool = False

    @model_validator(mode="after")
    def _resolve_mode(self) -> PlaidLinkTokenCreateIn:
        if self.item_id is not None:
            if self.products is not None or self.optional_products is not None:
                raise ValueError("products and optional_products are not allowed in update mode")
            return self
        if self.account_selection_enabled:
            raise ValueError("account_selection_enabled is only allowed in update mode")
        products = (
            _dedupe_products(self.products)
            if self.products is not None
            else list(DEFAULT_PLAID_PRODUCTS)
        )
        if self.optional_products is None:
            optional: list[PlaidProduct] = [] if "investments" in products else ["investments"]
        else:
            optional = _dedupe_products(self.optional_products)
        overlap = set(products) & set(optional)
        if overlap:
            raise ValueError(
                f"optional_products must not repeat products: {', '.join(sorted(overlap))}"
            )
        self.products = products
        self.optional_products = optional
        return self


class PlaidLinkTokenOut(BaseModel):
    link_token: str
    expiration: str | None
    request_id: str | None
    mode: Literal["create", "update"]
    item_id: int | None


class PlaidExchangePublicTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_token: PublicTokenStr
    institution_id: OptionalInstitutionIdStr = None
    institution_name: OptionalInstitutionStr = None
    initial_sync: StrictBool = True
    reason: ReasonStr = "Connect Plaid item"


class PlaidLinkedAccountOut(BaseModel):
    account_id: int
    external_account_id: str
    plaid_name: str
    official_name: str | None
    plaid_type: str
    plaid_subtype: str | None
    account_name: str
    account_status: AccountStatus


class PlaidItemOut(BaseModel):
    id: int
    external_item_id: str
    institution_id: str | None
    institution_name: str | None
    status: PlaidItemStatus
    products: list[str]
    available_products: list[str]
    error_code: str | None
    error_message: str | None
    last_synced_at: str | None
    last_sync_error_at: str | None
    disconnected_at: str | None
    created_at: str
    updated_at: str
    accounts: list[PlaidLinkedAccountOut]


class PlaidSyncItemResultOut(BaseModel):
    item_id: int
    external_item_id: str
    status: PlaidSyncStatus
    synced_at: str | None
    accounts_created: int = 0
    accounts_updated: int = 0
    holdings_updated: int = 0
    snapshots_created: int = 0
    rates_created: int = 0
    transactions_added: int = 0
    transactions_modified: int = 0
    transactions_removed: int = 0
    transactions_skipped_pending: int = 0
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


class PlaidExchangeOut(BaseModel):
    item: PlaidItemOut
    sync: PlaidSyncItemResultOut | None


class PlaidCompleteUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sync: StrictBool = True
    refresh_balances: StrictBool = False
    reason: ReasonStr = "Complete Plaid item update"


class PlaidCompleteUpdateOut(BaseModel):
    item: PlaidItemOut
    sync: PlaidSyncItemResultOut | None


class PlaidSyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_balances: StrictBool = False
    reason: ReasonStr = "Sync Plaid item"


class PlaidBatchSyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_balances: StrictBool = False
    reason: ReasonStr = "Sync Plaid items"


class PlaidBatchSyncOut(BaseModel):
    synced_count: int
    failed_count: int
    skipped_count: int
    results: list[PlaidSyncItemResultOut]


class PlaidDisconnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archive_accounts: StrictBool = False
    force: StrictBool = False
    reason: ReasonStr = "Disconnect Plaid item"


class BudgetAccountSettingOut(BaseModel):
    account_id: int
    account_name: str
    included: bool


class BudgetAccountSettingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    included: StrictBool
    reason: ReasonStr = "Update budget account inclusion"


class BudgetTargetFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: AmountStr | None
    asset_id: StrictInt | None = None
    applies: Literal["onward", "this_month"]
    clear_future: StrictBool = False

    @model_validator(mode="after")
    def _validate_target(self) -> BudgetTargetFields:
        if self.amount is None and self.asset_id is not None:
            raise ValueError("asset_id requires an amount")
        if self.clear_future and self.applies == "this_month":
            raise ValueError("clear_future requires an onward target")
        return self


class BudgetTargetIn(BudgetTargetFields):
    reason: ReasonStr = "Set budget target"


class BudgetTargetEntryIn(BudgetTargetFields):
    category_id: StrictInt


class BudgetTargetsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targets: list[BudgetTargetEntryIn] = Field(min_length=1)
    reason: ReasonStr = "Set budget targets"

    @model_validator(mode="after")
    def _unique_categories(self) -> BudgetTargetsIn:
        if len({t.category_id for t in self.targets}) != len(self.targets):
            raise ValueError("Only one target per category is allowed")
        return self


class ResolvedBudgetTarget(BaseModel):
    category_id: int
    target_amount: str | None
    target_asset_id: int | None
    target_source: Literal["this_month", "onward", "none"]
    baseline_effective_from: str | None


class BudgetTargetOut(ResolvedBudgetTarget):
    month: str


class BudgetValuationOut(BaseModel):
    is_valuation_complete: bool
    missing_rate_asset_ids: list[int]
    unknown_asset_ids: list[int]


class BudgetCategoryOut(ResolvedBudgetTarget, BudgetValuationOut):
    category_name: str
    group_id: int
    group_name: str
    planned: str
    actual: str
    difference: str


class BudgetSummaryOut(BudgetValuationOut):
    planned_inflow: str
    planned_outflow: str
    planned_net: str
    inflow: str
    outflow: str
    net: str
    outflow_difference: str
    uncategorized_inflow: str
    uncategorized_outflow: str


class MonthlyBudgetOut(BaseModel):
    month: str
    quote_asset_id: int
    summary: BudgetSummaryOut
    categories: list[BudgetCategoryOut]
