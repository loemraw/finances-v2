"""What a bank says about its accounts, whichever service it came through."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..schemas import Kind
from .bank_text import for_a_name, one_line
from .connections import Problem


@dataclass(frozen=True)
class BankTransaction:
    id: str  # unique only within its account
    day: date  # when it happened, or posted if the bank doesn't say
    is_day_known: bool
    posted: date
    amount: Decimal  # negative if it leaves the account
    payee: str
    description: str
    memo: str


@dataclass(frozen=True)
class BankHolding:
    symbol: str  # or else it goes by its name
    name: str
    shares: Decimal
    value: Decimal


@dataclass
class BankAccount:
    name: str
    bank: str
    asset: str
    balance: Decimal
    day: date
    # When the service last got anything from the bank, if it's known. More may come from before.
    heard: date | None
    # Whether what's owed is negative here, as in the books. Otherwise that depends on the bank.
    is_signed: bool = False
    kind: Kind | None = None  # if the bank says it
    last4: str | None = None
    holdings: Sequence[BankHolding] | None = None  # if they were asked for
    # How many decimals the cash besides those has. All that are left of the balance if None.
    cash_decimals: int | None = None
    transactions: dict[str, BankTransaction] = field(default_factory=dict)
    problem: Problem | None = None


@dataclass(frozen=True)
class UnreadableAccount:
    """One whose balance, or the day or the currency of it, is missing or nonsense."""

    name: str
    bank: str
    asset: str
    problem: Problem
    kind: Kind | None = None
    last4: str | None = None


def can_be_here(asset: str) -> bool:
    """Whether a currency can. SimpleFIN lets a bank make one up, with a web address as name."""
    return bool(asset) and for_a_name(asset) == asset and "://" not in asset


class UnfitError(Exception):
    """Why an account can't come in as the bank gives it, for the person."""


def refuse_other_currency(who: str, called: str, given: str, currency: str) -> None:
    if given != currency:
        raise UnfitError(
            f"{who} gives the value of {called} in {one_line(given)}, and the app can only "
            f"keep it in {currency}, as the account is."
        )


@dataclass(frozen=True)
class Answer:
    name: str
    accounts: Mapping[str, BankAccount]  # by the bank's ids
    unreadable: Mapping[str, UnreadableAccount]
    missing: Mapping[str, Problem]  # accounts it had before, and why they aren't there
    problem: Problem | None
    # Whether something may be missing for any account, because the problem isn't about one bank.
    is_incomplete: bool
    # Those of `Asked.shared` for which all of the history is there by now.
    complete: Collection[str] = ()
