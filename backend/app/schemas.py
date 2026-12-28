"""What the HTTP API takes and gives. Amounts are exact decimal strings."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from .money import canonicalize_quantity, canonicalize_rate
from .validation import MONTH_RE, normalize_iso_date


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


def _month(raw: object) -> str:
    if not isinstance(raw, str) or not MONTH_RE.fullmatch(raw):
        raise ValueError("The month must be one like 2026-12")
    return raw


def _price(raw: str) -> str:
    return canonicalize_rate(raw, field="The price")


def _amount(raw: str) -> str:
    return canonicalize_quantity(raw, field="The amount")


def _written_out(raw: str) -> str:
    if "e" in raw.lower():
        raise ValueError("Write the number out, without an exponent")
    return raw


# Only spaces are cut off. A line break is refused later on, also at the end.
Trimmed = AfterValidator(lambda text: text.strip(" "))
Text = Annotated[str, StringConstraints(max_length=120), Trimmed]
Note = Annotated[str, StringConstraints(max_length=500), Trimmed]
Day = Annotated[date, BeforeValidator(_day)]
Month = Annotated[str, BeforeValidator(_month)]
WrittenOut = AfterValidator(_written_out)
Quantity = Annotated[str, WrittenOut, AfterValidator(canonicalize_quantity)]
Amount = Annotated[str, WrittenOut, AfterValidator(_amount)]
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
    """`today` is the last day that figures can be about, which a browser elsewhere may not have."""

    today: str
    main: str | None
    assets: list[AssetOut]
    banks: list[str]
    problem: str | None


class MainAssetIn(_Input):
    symbol: Text
    name: Text | None = None


# Accounts


class TotalOut(BaseModel):
    """`value` is null if nothing in it can be valued, or if there's no main asset."""

    value: str | None
    missing: list[str]


class AmountOut(BaseModel):
    asset: str
    quantity: str


class BankSaysOut(BaseModel):
    """What the bank of a synced account last said that it has, with the sign it has here."""

    balance: AmountOut
    date: str
    differs: bool


class ProblemOut(BaseModel):
    message: str
    url: str | None
    needs_login: bool  # which the app can ask for, at Plaid
    needs_token: bool  # another setup token from SimpleFIN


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
    budget_under: str | None
    closed: str | None
    updated: str | None
    total: TotalOut
    holdings: list[HoldingOut]
    bank_says: BankSaysOut | None
    bank_problem: ProblemOut | None  # why it may not be as its bank has it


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
    """Only what's given changes. A null takes away what can be left out, such as the bank."""

    name: Text | None = None
    bank: Text | None = None
    last4: Annotated[str, StringConstraints(max_length=16), Trimmed] | None = None
    everyday: bool | None = None
    budget_under: str | None = None
    closed: Day | None = None


class HoldingUpdateIn(_Input):
    asset: Text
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
    recognized_move: bool  # it was two transactions at the banks


class EntryDeleteIn(_Input):
    expected: str


# Banks


type Provider = Literal["simplefin", "plaid"]


class BankAccountOut(BaseModel):
    id: str
    name: str
    bank: str
    balance: AmountOut | None  # null together with its day, if there never was a readable one
    balance_date: str | None
    holdings: int
    account: str | None
    problem: ProblemOut | None
    listed: bool  # whether the bank still has it, so that nothing else can be in its place
    # Whether a positive balance is owed. Null if it's no card or loan, or not known yet.
    owed: bool | None
    asks_owed: bool  # a positive balance waits for that answer
    kind: Kind | None  # what the bank says it is, if it does
    last4: str | None


class LastSyncOut(BaseModel):
    """What the last sync that was tried did, whoever or whatever started it."""

    at: datetime
    added: int
    moves: int
    balances: int
    left_out: int  # accounts in the books that couldn't be updated


class ConnectionOut(BaseModel):
    id: str
    provider: Provider
    name: str
    synced: datetime | None
    next_sync: datetime | None  # null if it doesn't sync by itself
    syncing: bool
    waiting_for_history: bool  # while it syncs, and the bank has more to send first
    last_sync: LastSyncOut | None
    problem: ProblemOut | None
    accounts: list[BankAccountOut]


class AlertOut(BaseModel):
    """`login` if only the person can help, and `stale` if syncs have failed for days."""

    kind: Literal["login", "stale"]
    text: str
    connection: str


class AlertsOut(BaseModel):
    alerts: list[AlertOut]


class DisconnectedOut(BaseModel):
    note: str  # what the person has to know about it


class PlaidOut(BaseModel):
    ready: bool  # there are keys
    sandbox: bool  # with test banks only
    waiting: bool  # someone may still be at Plaid's page


class ConnectionsOut(BaseModel):
    connections: list[ConnectionOut]
    plaid: PlaidOut


class LinkIn(_Input):
    """The connection to log in to again, or to choose accounts of. None is for a new one."""

    connection: str | None


class LinkOut(BaseModel):
    url: str
    expires: datetime


class LinksFinishedOut(BaseModel):
    connections: list[ConnectionOut]  # the ones that someone was done with
    gave_up: bool  # said once
    gave_up_on: str | None  # the connection that's as it was, unless it was about a new one
    waiting: bool


class TokenIn(_Input):
    token: Annotated[str, StringConstraints(max_length=5000)]


class BankAccountIn(_Input):
    """An account at the bank to bring in: as a new one, or into one that's already here."""

    id: str
    owed: bool | None = None  # whether a positive balance is what's owed
    new: AccountCreateIn | None = None
    account: str | None = None

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.new is None) == (self.account is None):
            raise ValueError("Say for each account whether it's a new one or which one it is.")
        return self


class BankAccountsIn(_Input):
    since: Day
    accounts: Annotated[list[BankAccountIn], Field(min_length=1)]


class OwedIn(_Input):
    owed: bool


class SyncOut(BaseModel):
    added: int
    moves: int
    balances: int
    connection: ConnectionOut


# Transactions


class TransactionKind(StrEnum):
    SPENDING = "spending"
    INCOME = "income"
    MOVE = "move"
    TRADE = "trade"
    OTHER = "other"


class Review(StrEnum):
    """hledger's own marks: `!` for what's to review, and `*` for what's reviewed."""

    TO_REVIEW = "to_review"
    REVIEWED = "reviewed"


class PostingOut(BaseModel):
    """`cost` is what all of it cost together, also where the books say what one did."""

    account: str
    amount: AmountOut
    cost: AmountOut | None
    note: str | None


class TransactionOut(BaseModel):
    """`text` is how it's written in the books, to give as `expected` with a change.

    `counted` is the part of it that a list was asked for, in the main asset.
    """

    id: str
    date: str
    payee: str
    note: str | None
    review: Review | None
    upcoming: bool
    kind: TransactionKind
    change: list[AmountOut]
    accounts: list[str]
    categories: list[str]
    postings: list[PostingOut]
    text: str
    counted: str | None = None


class TransactionsOut(BaseModel):
    """`to_review_version` is another one once `q` finds others to review, or one has changed.

    `counted_total` is what the `counted` of all pages come to, and `counted_count` how many
    transactions they have.
    """

    transactions: list[TransactionOut]
    next: str | None
    to_review: int
    to_review_found: int
    to_review_version: str
    counted_total: str | None = None
    counted_count: int | None = None


class TransactionCreateIn(_Input):
    """`amount` is the change in `account`, or what's moved from it to `to_account`."""

    date: Day
    payee: Text
    note: Note | None = None
    amount: Amount
    asset: Text | None = None
    account: str
    category: str | None = None
    to_account: str | None = None


class TransactionUpdateIn(_Input):
    """Only what's given changes. A null for `review` takes the mark away."""

    expected: str
    category: str | None = None
    new_category: Annotated[str, StringConstraints(max_length=240), Trimmed] | None = None
    review: Review | None = None


class HalvesOut(BaseModel):
    """What could be the other half of a move, the closest first."""

    transactions: list[TransactionOut]


class JoinIn(_Input):
    """The texts of both, as the person saw them."""

    expected: str
    other: str
    other_expected: str


class ReviewAllIn(_Input):
    q: str
    version: str


class EntryUpdateIn(_Input):
    """`new_categories` are those in the text that aren't in the books yet, to be added to them."""

    expected: str
    text: str
    new_categories: list[Annotated[str, StringConstraints(max_length=240)]] | None = None


class EntryReadIn(_Input):
    """`id` is the transaction that the text is for, if it's in the books already."""

    text: str
    id: str | None = None


class ReadPartOut(BaseModel):
    """One posting. `line` is where it is in the text, from 1.

    What a sale gained isn't always written, and then hledger adds a part for it. That one has the
    transaction's own line.
    """

    line: int
    account: str
    amounts: list[AmountOut]
    is_rest: bool
    is_new: bool


class ReadProblemOut(BaseModel):
    """hledger's own message. `line` is null if it's about the whole transaction."""

    message: str
    line: int | None


class ReadingOut(BaseModel):
    """How hledger reads a text that isn't saved yet. With a `problem` there are no parts."""

    review: Review | None
    parts: list[ReadPartOut]
    problem: ReadProblemOut | None


class CategoryOut(BaseModel):
    """`used` counts the parts of transactions in it."""

    id: str
    used: int


class CategoriesOut(BaseModel):
    categories: list[CategoryOut]


class PayeeOut(BaseModel):
    """`used` counts the transactions with it."""

    name: str
    used: int


class PayeesOut(BaseModel):
    payees: list[PayeeOut]


# The budget. Money out is negative, and money in is positive.


class TargetOut(BaseModel):
    amount: AmountOut
    value: TotalOut
    left: TotalOut
    only_month: bool
    by_hand: bool


class PartOut(BaseModel):
    id: str
    actual: TotalOut


class LineOut(BaseModel):
    id: str
    direction: Literal["in", "out"]
    actual: TotalOut
    target: TargetOut | None
    parts: list[PartOut]
    query: str


# For the spending view, payments are positive and refunds are negative.


class SpendingLineOut(BaseModel):
    id: str
    budgeted: TotalOut | None
    spent: TotalOut
    remaining: TotalOut | None


class SpendingDayOut(BaseModel):
    date: str
    spent: str | None
    pace: str


class SpendingSummaryOut(BaseModel):
    budgeted: TotalOut
    spent: TotalOut
    remaining: TotalOut | None
    days: list[SpendingDayOut] | None


class SpendingOut(BaseModel):
    today: str
    included: list[SpendingLineOut]
    outside: list[SpendingLineOut]
    outside_spent: TotalOut
    eligible: list[str]
    summary: SpendingSummaryOut | None


class BudgetOut(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)

    month: str
    money_in: TotalOut = Field(alias="in")
    money_out: TotalOut = Field(alias="out")
    left: TotalOut
    unexplained: TotalOut
    unexplained_query: str
    not_shown: TotalOut | None
    lines: list[LineOut]
    targetable: list[str]
    spending: SpendingOut


class TargetIn(_Input):
    """The amount is in the target's asset, or in the main one if there's no target yet."""

    id: str
    month: Month
    amount: Quantity | None
    only_month: bool


# Cash flow


class FlowPartOut(BaseModel):
    label: str
    value: str
    query: str


class FlowNodeOut(BaseModel):
    """`column` is where it's drawn: a source, all of them, a group, or a category in it.

    `parts` is what a category in a group is made of, if that's more than one place.
    """

    id: str
    label: str
    value: str
    column: int
    query: str | None
    parts: list[FlowPartOut]


class FlowLinkOut(BaseModel):
    source: str
    target: str
    value: str


class FlowOut(BaseModel):
    """`in`, `out` and `left` are as in a budget. The nodes and links have only positive values."""

    model_config = ConfigDict(serialize_by_alias=True)

    since: str = Field(alias="from")
    until: str = Field(alias="to")
    money_in: TotalOut = Field(alias="in")
    money_out: TotalOut = Field(alias="out")
    left: TotalOut
    nodes: list[FlowNodeOut]
    links: list[FlowLinkOut]


# What changed


class ReasonKind(StrEnum):
    INCOME = "income"
    SPENDING = "spending"
    ACCOUNT = "account"
    UNEXPLAINED = "unexplained"
    ADDED = "added"


class ReasonOut(BaseModel):
    """`effect` is what it did to the net worth or the account. `query` finds its transactions."""

    kind: ReasonKind
    account: str
    effect: str
    payees: list[str]
    count: int
    query: str


class MoneyOut(BaseModel):
    """`split` has the payees of transactions of one account whose other parts went both ways."""

    total: str
    reasons: list[ReasonOut]
    split: list[str]


class PriceReasonOut(BaseModel):
    """`is_first` is for an asset that had no price at the start and has one at the end."""

    asset: str
    effect: str
    quantity: str
    from_price: str | None
    to_price: str | None
    price_change_percent: str | None
    is_first: bool


class PricesOut(BaseModel):
    total: str
    reasons: list[PriceReasonOut]


class ChangesOut(BaseModel):
    """`start`, `money`, `prices` and `not_explained` add up to `end` in full digits."""

    model_config = ConfigDict(serialize_by_alias=True)

    since: str = Field(alias="from")
    until: str = Field(alias="to")
    account: str | None
    start: TotalOut
    end: TotalOut
    change: TotalOut
    money: MoneyOut
    prices: PricesOut
    not_explained: str | None


class LargestOut(BaseModel):
    kind: ReasonKind | Literal["price", "no_price"]
    name: str
    effect: str


class DayOut(BaseModel):
    date: str
    end: TotalOut
    change: str
    money: str
    prices: str
    not_explained: str | None
    largest: LargestOut | None


class DaysOut(BaseModel):
    days: list[DayOut]


class LaterTransactionOut(TransactionOut):
    since: Literal["added", "changed", "deleted"]


class LaterOut(BaseModel):
    """What the books said that day, and say now. `effect` is what the transactions make of it,
    and `others` the rest, such as a price that came later or an account that was archived.
    `counted` is how much more a transaction is now, so less than all of it if it was there
    before."""

    said: str
    says: str
    transactions: list[LaterTransactionOut]
    effect: str
    others: str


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
