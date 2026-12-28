"""What counts for the budget between two days, and what it comes to.

What counts is the money that crosses the line around the everyday accounts. hledger adds it up,
turned around so that money out is negative. A place is a category, or an account that isn't an
everyday one.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from datetime import date, timedelta
from decimal import Decimal

from ..books import Books, any_name, exactly, table
from ..money import plain
from ..schemas import Kind, TotalOut
from .overview import (
    OPENING,
    Tags,
    and_above,
    by_name,
    categories,
    identities,
    is_category,
    needed_main_asset,
    shown_under,
)
from .prices import worth_then
from .search import account_inside

EQUITY = "acct:^Equity(:|$)"
_EQUITY_RE = re.compile("Equity(:|$)", re.IGNORECASE)  # like hledger's queries

type Amounts = dict[str, Decimal]  # by asset, without those that come to nothing


class Places:
    """What the budget knows about the accounts: which are places, and where each is shown."""

    def __init__(self, names: Iterable[str], declared: Mapping[str, Tags]) -> None:
        self._accounts = identities(names, declared)
        self.names = self._accounts.keys()
        self.categories = categories(self._accounts)
        self.everyday = {a.id for a in self._accounts.values() if a.is_everyday}
        self.equity = {name for name in self._accounts if _EQUITY_RE.match(name)}
        self.all = self._accounts.keys() - self.everyday - self.equity
        self.shown_under = {
            name: category
            for name in self.all
            if not is_category(name)
            and (category := shown_under(self._accounts[name], self.categories))
        }

    @property
    def targetable(self) -> set[str]:
        return (self.all | self.categories) - self.shown_under.keys()

    def is_place(self, name: str) -> bool:
        """Also for a name that only a target has."""
        return name not in self.everyday and not _EQUITY_RE.match(name)

    def around(self, name: str) -> list[str]:
        """The place itself and all it's in, from the closest one on."""
        category = self.shown_under.get(name)
        return [*and_above(name), *(and_above(category) if category else ())]

    def add_up(self, one: str, other: str) -> bool:
        """Whether what's meant for one is also counted in the other."""
        return one in self.around(other) or other in self.around(one)

    def title(self, name: str) -> str:
        """What the page calls it."""
        account = self._accounts.get(name)
        if account is None or is_category(name):
            return (name.partition(":")[2] or name).replace(":", ": ")
        return account.title

    def line_of(self, name: str, targets: Iterable[str]) -> str:
        """The line that a place belongs to, given those with a target."""
        around = self.around(name)
        if with_target := [place for place in around if place in targets]:
            return name if name in with_target and name in self.shown_under else with_target[-1]
        joined = set(self.shown_under.values())
        return next((place for place in around if place in joined), name)

    def group_of(self, name: str) -> str:
        """The outermost category that a place is in, or an account that's in none."""
        category = name if is_category(name) else self.shown_under.get(name)
        if category is None:
            return name
        *_, outermost = (level for level in and_above(category) if is_category(level))
        return outermost

    def line_in_group(self, name: str) -> str:
        """The category right below its group that a place is in, or itself if it's in none."""
        category = name if is_category(name) else self.shown_under.get(name)
        group = self.group_of(name)
        below = [level for level in and_above(category or name) if level.startswith(f"{group}:")]
        return below[-1] if below else name

    def pattern(self, names: Set[str], line: str) -> str:
        """Fits these places. It's short if they're the line with all that's under it."""
        under = {name for name in self.names if line in strictly_above(name)}
        if under and {line, *under} <= names:
            return any_name(sorted(names - under - {line}), above=[line])
        return any_name(sorted(names))

    def kind(self, name: str) -> Kind | None:
        """What kind of account it is. A category has none."""
        account = self._accounts.get(name)
        return account.kind if account and not is_category(name) else None


class Tally:
    """What crossed the line from one day until before another one, for each place by itself."""

    def __init__(self, books: Books, start: date, end: date, *, today: date | None = None) -> None:
        self._books = books
        assets = books.assets()
        self.main = needed_main_asset(assets)
        self.by_name = by_name(assets, self.main)
        names = books.names()
        self.places = Places(names.accounts, books.accounts())
        self.start = start
        self.today = today or date.today()
        # Later transactions don't count yet.
        self._until = min(end, self.today + timedelta(days=1))
        self._everyday = any_name((), above=topmost(self.places.everyday))
        self._opening = any_name((), above=[OPENING])

        self.worth = worth_then(self.main)
        self.as_table = ["-O", "csv", "--layout", "bare", *exactly(names.assets)]
        self._days = ["-b", str(start), "-e", str(self._until)]
        counted = [
            *(f'any:"acct:{self._everyday}"', f'not:any:"acct:{self._opening}"'),
            *self._days,
        ]
        self.balance = [
            *("balance", "-N", "--invert", *self.as_table, *self.worth),
            *(*counted, f"not:acct:{self._everyday}"),
        ]
        # The figures are about the other side of the everyday accounts. This has both sides of each
        # transaction, which come to nothing if it balances within these days.
        self.remainders = ["balance", "--pivot", "id", *self.as_table, *self.worth, *counted]

    @property
    def questions(self) -> dict[str, list[str]]:
        """What to ask hledger, for `read`. Nothing if it's all still to come."""
        if self.start >= self._until:
            return {}
        days = ["-O", "csv", *self._days]
        return {
            "places": [*self.balance, "--flat", f"not:{EQUITY}"],
            "left": [*self.balance, "--depth", "0", f"not:{EQUITY}"],
            "openings": ["register", f"acct:{self._opening}", *days],
            "tagged by hand": ["register", "tag:^everyday$", f"not:acct:{self._everyday}", *days],
        }

    def read(self, said: Mapping[str, str]) -> None:
        self._is_tag_exact = not table(said.get("tagged by hand", ""))
        self._has_openings = bool(table(said.get("openings", "")))
        self.happened = by_account(said.get("places", ""))
        self.left = together(said.get("left", ""))
        self.ins = [name for name, found in self.happened.items() if self.sign(found) > 0]
        self.outs = [name for name in self.happened if name not in self.ins]

    def add_up(self, groups: Sequence[Sequence[str]]) -> list[Amounts]:
        """What each group of places comes to. hledger is only asked about more than one."""
        several = [group for group in groups if len(group) > 1]
        commands = [[*self.balance, "--depth", "0", f"acct:{any_name(g)}"] for g in several]
        answers = iter(self._books.outputs(*commands) if commands else ())
        return [
            together(next(answers)) if len(group) > 1 else self.happened[group[0]] if group else {}
            for group in groups
        ]

    def sign(self, amounts: Amounts) -> int:
        """1 for money in, -1 for money out, 0 for neither. What has no price only decides alone."""
        for asset in (self.main, *sorted(amounts, key=self.by_name)):
            if amount := amounts.get(asset):
                return 1 if amount > 0 else -1
        return 0

    def size(self, amounts: Amounts) -> tuple[bool, Decimal]:
        """Sorts the largest first, and what has no price last."""
        value = amounts.get(self.main, Decimal(0))
        return bool(amounts) and not value, -abs(value)

    def total(self, amounts: Amounts) -> TotalOut:
        """What has no price is still in its own asset."""
        missing = sorted(amounts.keys() - {self.main}, key=self.by_name)
        value = amounts.get(self.main)
        nothing_valued = missing and value is None
        return TotalOut(
            value=None if nothing_valued else plain(value or Decimal(0)), missing=missing
        )

    def search(self, accounts: str) -> str:
        """Finds the transactions behind the figures of these accounts, on the Transactions page."""
        # What `tomorrow` means would depend on when and where the search is used. In a month to
        # come this range ends before it starts, so hledger finds nothing.
        days = f"{self.start}..{self._until}"
        is_from_first_to_first = self.start.day == self._until.day == 1
        if is_from_first_to_first and 28 <= (self._until - self.start).days <= 31:
            days = str(self.start)[:7]
        everyday = "any:tag:^everyday$" if self._is_tag_exact else account_inside(self._everyday)
        without = f" not:{account_inside(self._opening)}" if self._has_openings else ""
        return f'date:{days} acct:"{accounts}" {everyday}{without}'


def by_account(output: str) -> dict[str, Amounts]:
    found: defaultdict[str, Amounts] = defaultdict(dict)
    for row in table(output):
        if amount := Decimal(row["balance"]):
            found[row["account"]][row["commodity"]] = amount
    return dict(found)


def together(output: str) -> Amounts:
    """The amounts of a report with `--depth 0`, which has everything in one."""
    amounts = [(row["commodity"], Decimal(row["balance"])) for row in table(output)]
    return {asset: amount for asset, amount in amounts if amount}


def strictly_above(name: str) -> list[str]:
    return list(and_above(name))[1:]


def topmost(names: Iterable[str]) -> list[str]:
    """Those that aren't under another one of them."""
    known = set(names)
    return sorted(name for name in known if known.isdisjoint(strictly_above(name)))
