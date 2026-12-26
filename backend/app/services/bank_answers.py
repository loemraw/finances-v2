"""What a bank says about its accounts, whichever service it came through."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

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
    symbol: str
    name: str
    shares: Decimal
    value: Decimal


@dataclass
class BankAccount:
    name: str
    bank: str
    asset: str
    balance: Decimal  # with the sign the bank gave
    day: date
    holdings: Sequence[BankHolding] = ()
    transactions: dict[str, BankTransaction] = field(default_factory=dict)
    problem: Problem | None = None


@dataclass(frozen=True)
class UnreadableAccount:
    """One whose balance, or the day of it, is nonsense."""

    name: str
    bank: str
    asset: str
    problem: Problem


@dataclass(frozen=True)
class Answer:
    name: str
    accounts: Mapping[str, BankAccount]  # by the bank's ids
    unreadable: Mapping[str, UnreadableAccount]
    missing: Mapping[str, Problem]  # accounts it had before, and why they aren't there
    problem: Problem | None
    # Whether something may be missing for any account, because the problem isn't about one bank.
    is_incomplete: bool
