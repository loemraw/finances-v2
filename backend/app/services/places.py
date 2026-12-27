"""Where joining two transactions, or taking a move apart, may put what comes of it.

An update (`= 100 USD`) says what an account has at that point. So what the account has today
depends on whether a transaction comes before its latest update or after it. hledger goes by the
day, and within a day by the order in the files.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from ..books import Draft, exact_account, parse_report, without_lot
from .errors import DomainValidationError
from .overview import Identity, and_above, quantities_command, read_quantities


@dataclass(frozen=True)
class _Update:
    id: str
    day: date
    number: int  # within the books, by which hledger orders those of one day
    account: str
    asset: str | None  # None for all of them (`== 100 USD`)
    counts_below: bool  # the accounts below it as well (`=* 100 USD`)

    @property
    def order(self) -> tuple[date, int]:
        return self.day, self.number

    def is_about(self, account: str, asset: str) -> bool:
        is_above = self.counts_below and account.startswith(f"{self.account}:")
        return (self.account == account or is_above) and self.asset in (None, asset)


@dataclass(frozen=True)
class Neighbor:
    """An update, and whether something comes after it or before it."""

    update: _Update
    is_after: bool


@dataclass(frozen=True)
class Place:
    """Between two updates of one day, if there are any."""

    after: _Update | None
    before: _Update | None

    @property
    def ids(self) -> dict[str, str]:
        """How `Draft.add` and `Draft.move` take it: next to one of the two."""
        if self.before:
            return {"before": self.before.id}
        return {"after": self.after.id} if self.after else {}

    def has(self, number: int) -> bool:
        """Whether the transaction with this number in the books is there already."""
        return (self.after is None or self.after.number < number) and (
            self.before is None or number < self.before.number
        )


class Updates:
    """The updates of some accounts from one day on, and where they are among transactions."""

    def __init__(self, draft: Draft, accounts: Iterable[str], since: date) -> None:
        names = dict.fromkeys(name for account in accounts for name in and_above(account))
        command = ["print", "-O", "json", *map(exact_account, names), "-b", str(since)]
        [printed] = draft.outputs(command)
        self._order: dict[str, tuple[date, int]] = {}
        self._updates: list[_Update] = []
        for entry in parse_report(printed):
            entry_id = next((value for name, value in entry["ttags"] if name == "id"), "")
            self._order[entry_id] = (date.fromisoformat(entry["tdate"]), entry["tindex"])
            self._updates += [
                _Update(
                    id=entry_id,
                    day=date.fromisoformat(posting["pdate"] or entry["tdate"]),
                    number=entry["tindex"],
                    account=without_lot(posting["paccount"]),
                    asset=None if said["batotal"] else said["baamount"]["acommodity"],
                    counts_below=said["bainclusive"],
                )
                for posting in entry["tpostings"]
                if (said := posting["pbalanceassertion"])
            ]

    def number_of(self, entry_id: str) -> int:
        return self._order[entry_id][1]

    def around(self, entry_id: str, account: str, asset: str) -> list[Neighbor]:
        """What says how much of an asset an account has, before and after a transaction."""
        return [
            Neighbor(update, is_after=update.order < self._order[entry_id])
            for update in self._updates
            if update.id != entry_id and update.is_about(account, asset)
        ]

    def around_new(self, day: date, account: str, asset: str) -> list[Neighbor]:
        """The same for one that would be added at the end of a day."""
        return [
            Neighbor(update, is_after=update.day <= day)
            for update in self._updates
            if update.is_about(account, asset)
        ]


def choose_place(
    days: Sequence[date],
    around: Sequence[Sequence[Neighbor]],
    accounts: Mapping[str, Identity],
    *,
    refuse: str,
) -> tuple[date, Place]:
    """The first of these days that has a place on the same side of every update, and that place.

    `around` is what `Updates.around` gives for each account it's about. If there's no such day,
    only those updates count that make a difference today. `refuse` starts the message if that
    doesn't help either.
    """
    that_matter = [one for some in around for one in _that_matter(some)]
    for neighbors in ([one for some in around for one in some], that_matter):
        if found := find_place(days, neighbors):
            return found
    update = _in_the_way(days[0], that_matter)
    assert update is not None
    title = accounts[update.account].title if update.account in accounts else update.account
    raise DomainValidationError(
        f"{refuse} the balance of {title}, because of its update on {update.day}."
    )


def find_place(days: Sequence[date], neighbors: Sequence[Neighbor]) -> tuple[date, Place] | None:
    """The first of these days that has a place on the same side of every update, and that place."""
    for day in days:
        if _in_the_way(day, neighbors) is None:
            return day, _place(day, neighbors)
    return None


def _that_matter(neighbors: Sequence[Neighbor]) -> list[Neighbor]:
    """Those on which it depends what the account has today, and in the end."""
    by_order = sorted(neighbors, key=lambda one: one.update.order)
    until_today = [one for one in by_order if one.update.day <= date.today()]
    return [*until_today[-1:], *by_order[-1:]]


def _in_the_way(day: date, neighbors: Sequence[Neighbor]) -> _Update | None:
    """An update that nothing on this day can be on the right side of, given the others."""
    of_day = [one for one in neighbors if one.update.day == day]
    numbers = [one.update.number for one in of_day if not one.is_after]
    for one in neighbors:
        if one.update.day == day:
            is_wrong = one.is_after and any(number < one.update.number for number in numbers)
        else:
            is_wrong = one.is_after != (one.update.day < day)
        if is_wrong:
            return one.update
    return None


def _place(day: date, neighbors: Sequence[Neighbor]) -> Place:
    of_day = [one for one in neighbors if one.update.day == day]
    after = [one.update for one in of_day if one.is_after]
    before = [one.update for one in of_day if not one.is_after]
    return Place(
        after=max(after, key=lambda update: update.number, default=None),
        before=min(before, key=lambda update: update.number, default=None),
    )


def keep_balances(
    draft: Draft,
    has: Sequence[str],
    assets: Collection[str],
    accounts: Mapping[str, Identity],
    *,
    refuse: str,
    because: str = "",
    besides: Collection[str] = (),
) -> None:
    """Have hledger confirm that every own account still has what it had.

    `has` is what it said to `balances_commands` before. `refuse` starts the message if it doesn't,
    and `because` ends it.
    """
    before = [read_quantities(answer) for answer in has]

    def judge(answers: list[str]) -> None:
        for was, is_now in zip(before, map(read_quantities, answers), strict=True):
            for account in was.keys() | is_now.keys():
                held, holds = (
                    {asset: number for asset, number in some.get(account, {}).items() if number}
                    for some in (was, is_now)
                )
                if held != holds and account not in besides:
                    title = accounts[account].title if account in accounts else account
                    raise DomainValidationError(f"{refuse} the balance of {title}{because}.")

    draft.confirm(*balances_commands(assets), judge=judge)


def balances_commands(assets: Collection[str]) -> list[list[str]]:
    """What the own accounts have today, and with everything that's dated later."""
    return [quantities_command(assets, date.today()), quantities_command(assets)]
