"""Why the net worth or an account changed: what money did to it, and what prices did.

For each asset, prices did what its value changed by without what was paid for it. Money did the
opposite of what went to all other accounts. hledger says what each of these is worth: a purchase at
what was paid, and everything else at the price of its day. So both together are the whole change.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from itertools import pairwise

from ..books import (
    EXACT_PLACES,
    Books,
    PastBooks,
    amounts_of,
    exact_account,
    exact_accounts,
    exactly,
    rows,
    table,
    without_lot,
)
from ..money import plain
from ..schemas import (
    ChangesOut,
    DayOut,
    DaysOut,
    LargestOut,
    MoneyOut,
    PriceReasonOut,
    PricesOut,
    ReasonKind,
    ReasonOut,
    TotalOut,
)
from .errors import DomainValidationError
from .overview import (
    NO_ACCOUNT,
    OPENING,
    OWNED,
    Identity,
    and_above,
    by_name,
    identities,
    is_owned,
    needed_main_asset,
)
from .prices import (
    Prices,
    one_of_each,
    price_text,
    prices_command,
    read_prices,
    value_of,
    worth_then,
)
from .search import account_inside

# Enough to multiply and add up the largest amounts without rounding.
_DIGITS = 100
_PERCENT_PLACES = Decimal("0.01")
_MOST_PAYEES = 3
_ONE_DAY = timedelta(days=1)
_KINDS = {"income": ReasonKind.INCOME, "expenses": ReasonKind.SPENDING}

type _Amounts = dict[str, Decimal]  # by asset, without a 0


def price_change_percent(before: str | None, after: str | None) -> str | None:
    """Return the unit-price movement in percentage points, to two places.

    A percentage cannot be worked out without both prices or from a zero starting price.
    Keeping the calculation in Decimal avoids losing small price movements to float rounding.
    """
    if before is None or after is None:
        return None
    start = Decimal(before)
    end = Decimal(after)
    if not start:
        return None
    with localcontext() as context:
        context.prec = _DIGITS
        result = ((end - start) / start * 100).quantize(_PERCENT_PLACES, rounding=ROUND_HALF_UP)
    return "0.00" if result.is_zero() else format(result, ".2f")


def read_changes(books: Books, since: date, until: date, account: str | None) -> ChangesOut:
    """What happened between the ends of two days."""
    if since >= until:
        raise DomainValidationError("The first day has to be before the last one.")
    return books.at_once(lambda: _read_changes(books, since, until, account))


def _read_changes(books: Books, since: date, until: date, account: str | None) -> ChangesOut:
    with localcontext(prec=_DIGITS):
        found = _Changes(books, [since, until], account)
        [change] = found.changes()
        return ChangesOut.model_validate(
            {
                "from": str(since),
                "to": str(until),
                "account": account,
                "start": change.start.total,
                "end": change.end.total,
                "change": change.total,
                "money": MoneyOut(
                    total=plain(change.money),
                    reasons=[found.reason(change, reason) for reason in change.reasons],
                    split=change.split,
                ),
                "prices": PricesOut(
                    total=plain(change.prices),
                    reasons=[
                        found.price_reason(change, asset, effect)
                        for asset, effect in change.effects
                    ],
                ),
                "not_explained": change.not_explained,
            }
        )


def read_days(books: Books, until: date, count: int, account: str | None) -> DaysOut:
    """The same for each of so many days, the latest first."""
    if (until - date.min).days < count:
        raise DomainValidationError("There aren't that many days before that one.")
    return books.at_once(lambda: _read_days(books, until, count, account))


def _read_days(books: Books, until: date, count: int, account: str | None) -> DaysOut:
    with localcontext(prec=_DIGITS):
        bounds = [until - _ONE_DAY * back for back in range(count, -1, -1)]
        changes = _Changes(books, bounds, account).changes()
        return DaysOut(
            days=[
                DayOut(
                    date=str(day),
                    end=change.end.total,
                    change=plain(change.amount),
                    money=plain(change.money),
                    prices=plain(change.prices),
                    not_explained=change.not_explained,
                    largest=change.largest,
                )
                for day, change in reversed(list(zip(bounds[1:], changes, strict=True)))
            ]
        )


@dataclass(frozen=True)
class _Posting:
    day: str
    transaction: str
    account: str
    payee: str
    amounts: _Amounts


type Order = Callable[[str], tuple[bool, str, str]]


class Holdings:
    """What was held at the end of a day, and what it was worth."""

    def __init__(
        self, held: Mapping[tuple[str, str], Decimal], prices: Prices, main: str, order: Order
    ) -> None:
        self.prices = prices
        self.quantities: defaultdict[str, Decimal] = defaultdict(Decimal)
        self.values: defaultdict[str, Decimal] = defaultdict(Decimal)
        missing = set()
        # One account at a time, as on Accounts, so that both add up the same numbers.
        for (_, asset), quantity in held.items():
            value = value_of(asset, quantity, main, prices)
            self.quantities[asset] += quantity
            if value is None:
                missing.add(asset)
            else:
                self.values[asset] += value
        self.amount = sum(self.values.values(), Decimal(0))
        has_value = any(asset not in missing for _, asset in held)
        self.total = TotalOut(
            value=None if missing and not has_value else plain(self.amount),
            missing=sorted(missing, key=order),
        )


@dataclass
class _Reason:
    account: str
    effect: Decimal = Decimal(0)
    transactions: set[str] = field(default_factory=set)
    # What each of them comes to.
    payees: defaultdict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))


@dataclass(frozen=True)
class _Change:
    since: date
    until: date
    start: Holdings
    end: Holdings
    total: TotalOut
    amount: Decimal
    reasons: list[_Reason]
    effects: list[tuple[str, Decimal]]  # what prices did, by asset
    unpriced: Set[str]  # those of them where it's only what was paid or received
    money: Decimal
    prices: Decimal
    not_explained: str | None
    split: list[str]

    @property
    def largest(self) -> LargestOut | None:
        """The largest reason why it went up, or down, from money or prices, whichever did more.

        Something in the other one can be larger, such as a paycheck of which only a part came here.
        """
        ways = [total for total in (self.money, self.prices) if total * self.amount > 0]
        if not ways:
            return None
        found: list[tuple[str, Decimal, str]]
        if max(ways, key=abs) == self.money:
            found = [(r.account, r.effect, kind_of(r.account)) for r in self.reasons]
        else:
            found = [
                (asset, effect, "no_price" if asset in self.unpriced else "price")
                for asset, effect in self.effects
            ]
        # They're sorted by size.
        name, effect, kind = next(one for one in found if one[1] * self.amount > 0)
        return LargestOut.model_validate({"kind": kind, "name": name, "effect": plain(effect)})


def kind_of(account: str) -> ReasonKind:
    """What it means that money came from this account or went there."""
    if is_owned(account):
        return ReasonKind.ACCOUNT
    root = account.partition(":")[0].casefold()
    if root == "equity":
        opening = OPENING.casefold() in map(str.casefold, and_above(account))
        return ReasonKind.ADDED if opening else ReasonKind.UNEXPLAINED
    return _KINDS.get(root, ReasonKind.ACCOUNT)


def owned_accounts(books: Books | PastBooks) -> dict[str, Identity]:
    accounts = identities(books.names().accounts, books.accounts())
    return {name: account for name, account in accounts.items() if is_owned(name)}


def net_worth_accounts(books: Books | PastBooks, today: date) -> str:
    """A pattern for those that count for it, as on Accounts.

    That's all own ones, except a closed one that still holds something. What's moved there is gone,
    as if it were someone else's.
    """
    owned = owned_accounts(books)
    left_out: set[str] = set()
    if closed := [name for name, account in owned.items() if account.closed is not None]:
        commands = _held(books.names().assets, [today], exact_accounts(closed))
        for row in table(books.outputs(*commands)[0]):
            if Decimal(row["balance"]):
                left_out.add(without_lot(row["account"]))
    return exact_accounts(sorted(owned.keys() - left_out)) if left_out else OWNED


def read_worth(books: Books | PastBooks, own: str, day: date, main: str, order: Order) -> Holdings:
    """What these accounts held at the end of a day, and what that was worth."""
    symbols = books.names().assets
    commands = [*_held(symbols, [day], own), prices_command(symbols, main, *_until(day))]
    answers = books.outputs(*commands, also=one_of_each(symbols, day))
    return _ends(answers, [day], symbols, main, order)[0]


def _until(day: date) -> list[str]:
    return ["-e", str(day + _ONE_DAY)]


def _periods(bounds: Sequence[date]) -> list[list[str]]:
    """Options for reports about the ends of these days. Many in a row are one report."""
    if len(bounds) < 3:
        return list(map(_until, bounds))
    return [["-D", "-H", "-b", str(bounds[0]), *_until(bounds[-1])]]


def _held(symbols: Sequence[str], bounds: Sequence[date], own: str) -> list[list[str]]:
    as_table = ["-N", "-E", "-O", "csv", "--layout", "bare", *exactly(symbols)]
    return [["balance", *as_table, f"acct:{own}", *period] for period in _periods(bounds)]


def _ends(
    answers: Sequence[str], bounds: Sequence[date], symbols: Sequence[str], main: str, order: Order
) -> list[Holdings]:
    """What `_held` and the prices of the same days say."""
    middle = len(answers) // 2
    held: list[dict[tuple[str, str], Decimal]] = [{} for _ in bounds]
    priced: list[Prices] = []
    for output, prices in zip(answers[:middle], answers[middle:], strict=True):
        first = len(priced)
        for account, asset, *numbers in rows(output):
            for index, number in enumerate(numbers, first):
                if quantity := Decimal(number):
                    place = without_lot(account), asset
                    held[index][place] = held[index].get(place, Decimal(0)) + quantity
        # Without any asset there's nothing to hold either.
        priced += read_prices(prices, symbols, main) or [{} for _ in range(len(bounds) // middle)]
    return [
        Holdings(there, prices, main, order) for there, prices in zip(held, priced, strict=True)
    ]


class _Changes:
    """What hledger says about the days from the end of the first bound to that of the last."""

    def __init__(self, books: Books, bounds: Sequence[date], account: str | None) -> None:
        if bounds[-1] > date.today():
            raise DomainValidationError("What happens after today isn't known yet.")
        self._books = books
        self._bounds = bounds
        self._account = account
        assets = books.assets()
        self._main = needed_main_asset(assets)
        self._order = by_name(assets, self._main)
        self._symbols = books.names().assets
        if account is None:
            self._own = net_worth_accounts(books, date.today())
        elif account in owned_accounts(books):
            self._own = exact_account(account)
        else:
            raise DomainValidationError(NO_ACCOUNT)
        # On the first day, because what's asked about postings starts after it.
        self._also = one_of_each(self._symbols, bounds[0])

    def changes(self) -> list[_Change]:
        own = f"acct:{self._own}"
        # Not what never touched them, such as what's spent from a closed account that's left out.
        in_quotes = own.replace('"', ".")
        others = [f"not:{own}", f'any:"{in_quotes}"']
        exact = exactly(self._symbols)
        within = ["-b", str(self._bounds[0] + _ONE_DAY), "-e", str(self._bounds[-1] + _ONE_DAY)]
        moves = ["register", "-E", "-O", "csv", *exact, *within]
        worth = worth_then(self._main)
        holdings = _held(self._symbols, self._bounds, self._own)
        prices = [
            prices_command(self._symbols, self._main, *period) for period in _periods(self._bounds)
        ]
        said = self._books.outputs(
            *holdings,
            *prices,
            [*moves, own],
            [*moves, own, *worth],
            [*moves, *others, *worth],
            also=self._also,
        )
        *states, moved, paid, elsewhere = said
        ends = _ends(states, self._bounds, self._symbols, self._main, self._order)
        spent = self._spent(_postings(moved), _postings(paid))
        came: defaultdict[str, list[_Posting]] = defaultdict(list)
        for posting in _postings(elsewhere):
            came[posting.day].append(posting)

        found = []
        for index, (start, end) in enumerate(pairwise(ends)):
            since, until = self._bounds[index], self._bounds[index + 1]
            if len(ends) == 2:  # any number of days
                days = spent.keys() | came.keys()
            else:
                days = {str(until)} & (spent.keys() | came.keys())
            entries = [entry for day in sorted(days) for entry in spent.get(day, ())]
            postings = [posting for day in sorted(days) for posting in came.get(day, ())]
            found.append(self._change(since, until, start, end, entries, postings))
        return found

    def _spent(
        self, moved: Sequence[_Posting], paid: Sequence[_Posting]
    ) -> dict[str, list[tuple[str, Decimal]]]:
        """By day, what was paid for each asset, or what it was sold for."""
        mixed = {posting.day for posting in moved if len(posting.amounts.keys() - {self._main}) > 1}
        prices = self._prices_of(sorted(mixed))
        transactions: defaultdict[tuple[str, str], list[tuple[_Posting, _Amounts]]]
        transactions = defaultdict(list)
        for posting, worth in zip(moved, paid, strict=True):
            value = worth.amounts.get(self._main, Decimal(0))
            split = self._split(posting.amounts, value, prices.get(posting.day, {}))
            transactions[posting.day, posting.transaction].append((posting, split))
        spent: defaultdict[str, list[tuple[str, Decimal]]] = defaultdict(list)
        for (day, _), parts in transactions.items():
            self._at_par(parts)
            spent[day] += [entry for _, split in parts for entry in split.items()]
        return spent

    def _prices_of(self, days: Sequence[str]) -> dict[str, Prices]:
        commands = [
            prices_command(self._symbols, self._main, "-e", str(date.fromisoformat(day) + _ONE_DAY))
            for day in days
        ]
        if not commands:
            return {}
        said = self._books.outputs(*commands, also=self._also)
        read = [read_prices(output, self._symbols, self._main)[0] for output in said]
        return dict(zip(days, read, strict=True))

    def _split(self, amounts: _Amounts, value: Decimal, prices: Prices) -> _Amounts:
        """What each part of a posting was worth. A posting without an amount can have several."""
        if len(amounts) < 2:
            return dict.fromkeys(amounts, value)
        *parts, last = sorted(amounts, key=self._order)
        split = {
            asset: value_of(asset, amounts[asset], self._main, prices) or Decimal(0)
            for asset in parts
        }
        return {**split, last: value - sum(split.values())}

    def _at_par(self, parts: Sequence[tuple[_Posting, _Amounts]]) -> None:
        """Count the main asset as what it is, and what it was exchanged for at what that cost.

        The price of an exchange can be written with either side. With the main one, hledger gives
        what the other one was worth that day.
        """
        rest = Decimal(0)
        others: list[tuple[Decimal, int, _Amounts, str]] = []
        for posting, split in parts:
            for asset, value in split.items():
                if asset == self._main:
                    rest += value - posting.amounts[asset]
                else:
                    others.append((abs(value), len(others), split, asset))
        if rest and others:
            *_, split, asset = max(others, key=lambda other: other[:2])
            split[asset] += rest
            for posting, split in parts:
                if self._main in split:
                    split[self._main] = posting.amounts[self._main]

    def _change(
        self,
        since: date,
        until: date,
        start: Holdings,
        end: Holdings,
        spent: Sequence[tuple[str, Decimal]],
        elsewhere: Sequence[_Posting],
    ) -> _Change:
        effects: defaultdict[str, Decimal] = defaultdict(Decimal)
        for asset, value in end.values.items():
            effects[asset] += value
        for asset, value in [*start.values.items(), *spent]:
            effects[asset] -= value
        reasons: dict[str, _Reason] = {}
        for posting in elsewhere:
            reason = reasons.setdefault(posting.account, _Reason(posting.account))
            effect = -posting.amounts.get(self._main, Decimal(0))
            reason.effect += effect
            reason.transactions.add(posting.transaction)
            if posting.payee:
                reason.payees[posting.payee] += effect

        amount = end.amount - start.amount
        by_size = sorted(
            (reason for reason in reasons.values() if reason.effect),
            key=lambda reason: (-abs(reason.effect), reason.account),
        )
        prices = sorted(
            ((asset, effect) for asset, effect in effects.items() if effect),
            key=lambda one: (-abs(one[1]), self._order(one[0])),
        )
        rest = amount - _sum(r.effect for r in by_size) - _sum(effect for _, effect in prices)
        # Each of these was rounded once to the last digit that's kept, which is no one's fault.
        rounded = len(start.values) + len(end.values) + len(spent) + len(elsewhere)
        if rest and abs(rest) <= rounded * Decimal(1).scaleb(-EXACT_PLACES):
            if prices:
                asset, effect = prices[0]
                prices[0] = asset, effect + rest
                rest = Decimal(0)
            elif by_size:
                by_size[0].effect += rest
                rest = Decimal(0)
        nothing_known = start.total.value is None and end.total.value is None
        missing = {*start.total.missing, *end.total.missing}
        # What came and went in between, such as cash from a trip, isn't there at either end.
        moved = {asset for posting in elsewhere for asset in posting.amounts}
        unpriced = {
            asset
            for asset in moved | effects.keys()
            if value_of(asset, Decimal(1), self._main, end.prices) is None
        }
        missing |= moved & unpriced
        return _Change(
            since=since,
            until=until,
            start=start,
            end=end,
            total=TotalOut(
                value=None if nothing_known else plain(amount),
                missing=sorted(missing, key=self._order),
            ),
            amount=amount,
            reasons=by_size,
            effects=prices,
            unpriced=unpriced,
            money=_sum(reason.effect for reason in by_size),
            prices=_sum(effect for _, effect in prices),
            not_explained=plain(rest) if rest else None,
            split=self._payees_split(elsewhere),
        )

    def _payees_split(self, elsewhere: Sequence[_Posting]) -> list[str]:
        """Those of transactions whose other parts went both ways, if it's about one account.

        A paycheck of which a part goes to the 401k is one. It has more in it than what came here.
        """
        if self._account is None:
            return []
        parts: defaultdict[tuple[str, str], _Amounts]
        parts = defaultdict(lambda: defaultdict(Decimal))
        for posting in elsewhere:
            effect = -posting.amounts.get(self._main, Decimal(0))
            parts[posting.transaction, posting.payee][posting.account] += effect
        return sorted(
            {
                payee
                for (_, payee), by_account in parts.items()
                if payee and min(by_account.values()) < 0 < max(by_account.values())
            },
            key=lambda payee: (payee.casefold(), payee),
        )

    def reason(self, change: _Change, reason: _Reason) -> ReasonOut:
        days = f"date:{change.since + _ONE_DAY}..{change.until + _ONE_DAY}"
        account = exact_account(reason.account).replace('"', ".")
        payees = sorted(
            (one for one in reason.payees.items() if one[1]), key=lambda one: (-abs(one[1]), one[0])
        )
        return ReasonOut(
            kind=kind_of(reason.account),
            account=reason.account,
            effect=plain(reason.effect),
            payees=[payee for payee, _ in payees[:_MOST_PAYEES]],
            count=len(reason.transactions),
            query=f'{days} acct:"{account}" {account_inside(self._own)}',
        )

    def price_reason(self, change: _Change, asset: str, effect: Decimal) -> PriceReasonOut:
        before = price_text(asset, self._main, change.start.prices)
        after = price_text(asset, self._main, change.end.prices)
        return PriceReasonOut(
            asset=asset,
            effect=plain(effect),
            quantity=plain(change.end.quantities[asset]),
            from_price=before,
            to_price=after,
            price_change_percent=price_change_percent(before, after),
            is_first=before is None and after is not None,
        )


def _postings(output: str) -> list[_Posting]:
    found = []
    for row in table(output):
        account = row["account"]
        if account[0] in "([":  # a virtual posting
            account = account[1:-1]
        found.append(
            _Posting(
                day=row["date"],
                transaction=row["txnidx"],
                account=without_lot(account),
                payee=row["description"].partition("|")[0].strip(),
                amounts={asset: n for asset, n in amounts_of(row["amount"]).items() if n},
            )
        )
    return found


def _sum(numbers: Iterable[Decimal]) -> Decimal:
    return sum(numbers, Decimal(0))
