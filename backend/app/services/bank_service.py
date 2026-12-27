"""What the app needs from a service that reaches banks. SimpleFIN and Plaid are the two."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Set
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from ..schemas import Provider
from .bank_answers import Answer
from .bank_books import Source
from .connections import Problem
from .errors import DomainError


class BankTroubleError(DomainError):
    """Something about a connection that a person has to know or do, as opposed to a failure."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


@dataclass(frozen=True)
class Asked:
    """What to ask about a connection."""

    name: str  # what the connection was called last
    # From which day on the transactions are needed, for each account.
    starts: Mapping[str, date]
    # Those that are only coming in now. What's missing for them is worth waiting for.
    new: Set[str]
    # When someone began to share an account, if its history may still be on its way since then.
    shared: Mapping[str, datetime]
    # Up to which day each of those in `starts` has everything.
    reached: Mapping[str, date]
    # Accounts that should be in the answer, and those for which older ones are hardly needed.
    known: Set[str]
    unlikely: Collection[str]
    # Counts a request before it's made, and raises unless that many are allowed.
    count_request: Callable[[int], None]
    # Called when it waits until the bank has sent more.
    note_waiting: Callable[[], None]

    def is_behind(self, key: str, day: date) -> bool:
        """Whether an account that the bank last spoke of on this day can't have anything new."""
        reached = self.reached.get(key)
        return reached is not None and day <= reached


class BankService(Protocol):
    @property
    def provider(self) -> Provider: ...

    @property
    def furthest(self) -> timedelta:
        """How far back it can be asked."""

    @property
    def why_no_further(self) -> str: ...

    def source(self, connection_id: str, name: str) -> Source:
        """A connection with this name, as the books know it."""

    def fetch(self, access: str, asked: Asked) -> Answer:
        """What every account holds, and the transactions of those in `starts`."""

    def end(self, access: Callable[[], str]) -> str | None:
        """Give up the access, so that nobody can use it any more. Raises if that didn't work.

        Says what the person has to know about it, if there's anything.
        """
