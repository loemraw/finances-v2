"""What the HTTP API takes and gives. Amounts are exact decimal strings."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, StringConstraints

from .money import canonicalize_quantity, canonicalize_rate
from .validation import normalize_iso_date


class Kind(StrEnum):
    """What an account is, as its `kind:` tag says it."""

    CHECKING = "checking"
    SAVINGS = "savings"
    CREDIT_CARD = "credit_card"
    LOAN = "loan"
    INVESTMENTS = "investments"
    OTHER = "other"


def _day(raw: object) -> str:
    return normalize_iso_date(raw, field="The date")


def _price(raw: str) -> str:
    return canonicalize_rate(raw, field="The price")


def _written_out(raw: str) -> str:
    if "e" in raw.lower():
        raise ValueError("Write the number out, without an exponent")
    return raw


# Only spaces are cut off. A line break is refused later on, also at the end.
Trimmed = AfterValidator(lambda text: text.strip(" "))
Text = Annotated[str, StringConstraints(max_length=120), Trimmed]
Symbol = Annotated[str, StringConstraints(max_length=32), Trimmed]
Note = Annotated[str, StringConstraints(max_length=500), Trimmed]
Day = Annotated[date, BeforeValidator(_day)]
WrittenOut = AfterValidator(_written_out)
Quantity = Annotated[str, WrittenOut, AfterValidator(canonicalize_quantity)]
Price = Annotated[str, WrittenOut, AfterValidator(_price)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


# The books as a whole


class HealthOut(BaseModel):
    status: Literal["ok"]
    version: str
    hledger: str


class AssetOut(BaseModel):
    symbol: str
    name: str | None
    price: str | None
    price_date: str | None
    held: bool


class BookOut(BaseModel):
    main: str | None
    assets: list[AssetOut]
    banks: list[str]
    problem: str | None


class MainAssetIn(_Input):
    symbol: Symbol
    name: Text | None = None


# Accounts


class TotalOut(BaseModel):
    """`value` is null if nothing in it can be valued, or if there's no main asset."""

    value: str | None
    missing: list[str]


class HoldingOut(BaseModel):
    asset: str
    quantity: str
    price: str | None
    price_date: str | None
    value: str | None


class AccountOut(BaseModel):
    id: str
    name: str
    bank: str | None
    last4: str | None
    kind: Kind
    everyday: bool
    closed: str | None
    updated: str | None
    total: TotalOut
    holdings: list[HoldingOut]


class BankTotalOut(BaseModel):
    bank: str | None
    total: TotalOut


class AssetShareOut(BaseModel):
    id: str
    quantity: str
    value: str | None


class AssetTotalOut(BaseModel):
    asset: str
    quantity: str
    price: str | None
    price_date: str | None
    value: str | None
    accounts: list[AssetShareOut]


class AccountsOut(BaseModel):
    total: TotalOut
    banks: list[BankTotalOut]
    accounts: list[AccountOut]
    assets: list[AssetTotalOut]


class AccountCreateIn(_Input):
    name: Text
    bank: Text | None = None
    last4: Annotated[str, StringConstraints(max_length=16), Trimmed] | None = None
    kind: Kind


class AccountUpdateIn(_Input):
    """Only what's given changes. A null takes the bank, the digits or the closing day away."""

    name: Text | None = None
    bank: Text | None = None
    last4: Annotated[str, StringConstraints(max_length=16), Trimmed] | None = None
    everyday: bool | None = None
    closed: Day | None = None


class HoldingUpdateIn(_Input):
    asset: Symbol
    asset_name: Text | None = None
    quantity: Quantity | None = None
    price: Price | None = None
    date: Day
    note: Note | None = None


class HoldingUpdateOut(BaseModel):
    account: AccountOut
    newer: bool


# What happened in an account


class RegisterEntryOut(BaseModel):
    id: str
    date: str
    description: str
    change: str
    balance: str
    is_update: bool


class RegisterOut(BaseModel):
    entries: list[RegisterEntryOut]
    next: str | None


class EntryOut(BaseModel):
    id: str
    text: str
    file: str
    line: int


class EntryDeleteIn(_Input):
    expected: str


# History


class ChangeOut(BaseModel):
    id: str
    at: datetime
    message: str
    diff: str
    undone: bool
    can_undo: bool


class HistoryOut(BaseModel):
    changes: list[ChangeOut]
    next: str | None
