"""Where the money went in a month, and what it was meant to come to.

What counts is the money that crosses the line around the everyday accounts. hledger adds it up,
turned around so that money out is negative. A place is a category, or an account that isn't an
everyday one. A line is a place by itself, or several that belong together.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from ..books import (
    Books,
    Draft,
    MonthlyRule,
    Months,
    Rule,
    any_name,
    exactly,
    month_number,
    month_text,
    rows,
    table,
)
from ..money import difference, plain
from ..schemas import AmountOut, BudgetOut, LineOut, PartOut, TargetIn, TargetOut, TotalOut
from ..validation import MONTH_RE
from .errors import ConflictError, DomainValidationError
from .overview import (
    UNEXPLAINED,
    Tags,
    and_above,
    categories,
    identities,
    is_category,
    main_asset,
    shown_under,
)

_OPENING = "Equity:Opening balances"
_EQUITY = "acct:^Equity(:|$)"
_EQUITY_RE = re.compile("Equity(:|$)", re.IGNORECASE)  # like hledger's queries
_NO_MAIN_ASSET = "Choose your main asset first"
# How many months around a new target hledger is asked about, to see that it reads it as meant.
_MONTHS_BEFORE, _MONTHS_AFTER = 12, 25

type _Amounts = dict[str, Decimal]  # by asset, without those that come to nothing


class Places:
    """What the budget knows about the accounts: which are places, and where each is shown."""

    def __init__(self, names: Iterable[str], declared: Mapping[str, Tags]) -> None:
        self._accounts = identities(names, declared)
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

    def title(self, name: str) -> str:
        """What the page calls it."""
        account = self._accounts.get(name)
        if account is None or is_category(name):
            return (name.partition(":")[2] or name).replace(":", ": ")
        return f"{account.name} at {account.bank}" if account.bank else account.name

    def line_of(self, name: str, targets: Iterable[str]) -> str:
        """The line that a place belongs to, given those with a target."""
        around = self.around(name)
        if with_target := [place for place in around if place in targets]:
            return name if name in with_target and name in self.shown_under else with_target[-1]
        joined = set(self.shown_under.values())
        return next((place for place in around if place in joined), name)


def read_budget(books: Books, month: str | None) -> BudgetOut:
    today = date.today()
    if month is None:
        month = today.strftime("%Y-%m")
    elif not MONTH_RE.fullmatch(month):
        raise DomainValidationError("The month must be one like 2026-12")
    return _Month(books, month_number(month), today).read()


class _Month:
    """What hledger says about one month."""

    def __init__(self, books: Books, month: int, today: date) -> None:
        self._books = books
        self._month = month
        self._assets = books.assets()
        main = main_asset(self._assets)
        if main is None:
            raise ConflictError(_NO_MAIN_ASSET)
        self._main = main
        names = books.names()
        self._places = Places(names.accounts, books.accounts())
        self._rules = [
            rule for rule in books.rules() if isinstance(rule, MonthlyRule) and month in rule.months
        ]
        self._start, self._end = _first_day(month), _first_day(month + 1)
        # Later transactions don't count yet.
        self._is_over = self._end <= str(today)
        self._until = min(self._end, str(today + timedelta(days=1)))
        self._everyday = any_name((), above=_topmost(self._places.everyday))
        self._opening = any_name((), above=[_OPENING])

        exact = exactly(names.assets)
        self._worth = ["-B", f"--value=then,{main}"]
        as_table = ["--invert", "-O", "csv", "--layout", "bare", *exact]
        self._balance = [
            *("balance", "-N", *as_table, *self._worth),
            *(f'any:"acct:{self._everyday}"', f"not:acct:{self._everyday}"),
            f'not:any:"acct:{self._opening}"',
            *("-b", self._start, "-e", self._until),
        ]
        # `-M` stretches a report to whole months, so the targets are a question of their own.
        self._targets = [
            *("balance", "--budget", "-M", "-E", *as_table),
            *("any:acct:^$", "-b", self._start, "-e", self._end),
        ]

    def read(self) -> BudgetOut:
        said = self._ask()
        self._is_tag_exact = not table(said.get("tagged by hand", ""))
        self._has_openings = bool(table(said.get("openings", "")))
        happened = _by_account(said.get("places", ""))
        values, amounts = (_targets(said.get(name, "")) for name in ("values", "targets"))
        targets = self._outermost(
            {
                name
                for name in (*amounts, *(rule.account for rule in self._rules))
                if self._places.is_place(name)
            }
        )
        # Of the lines without a target, only those with money in them are there.
        members: dict[str, list[str]] = {target: [] for target in targets}
        for name in happened:
            members.setdefault(self._places.line_of(name, targets), []).append(name)

        ins = [name for name, found in happened.items() if self._sign(found) > 0]
        outs = [name for name in happened if name not in ins]
        money_in, money_out, *sums = self._add_up(happened, [ins, outs, *members.values()])
        lines = []
        for (name, parts), actual in zip(members.items(), sums, strict=True):
            meant = (values.get(name) or amounts.get(name, {})) if name in targets else None
            direction = self._direction(name, meant, actual)
            line = LineOut(
                id=name,
                direction=direction,
                actual=self._total(actual),
                target=self._target(name, amounts.get(name, {}), values.get(name, {}), actual)
                if name in targets
                else None,
                parts=[] if parts in ([], [name]) else self._parts(parts, happened),
                query=self._query(name, targets),
            )
            size = self._size(actual if meant is None else meant)
            lines.append(((meant is None, direction == "in", *size, name), line))
        equity = {name for name in self._places.equity if _OPENING not in and_above(name)}
        unexplained = any_name((), above=_topmost(equity or {UNEXPLAINED}))
        return BudgetOut.model_validate(
            {
                "month": month_text(self._month),
                "in": self._total(money_in),
                "out": self._total(money_out),
                "left": self._total(_together(said.get("left", ""))),
                "unexplained": self._total(_together(said.get("unexplained", ""))),
                "unexplained_query": self._search(unexplained),
                "lines": [line for _, line in sorted(lines, key=lambda placed: placed[0])],
                "targetable": sorted(
                    self._places.targetable, key=lambda name: (name.casefold(), name)
                ),
            }
        )

    def _ask(self) -> dict[str, str]:
        commands: dict[str, Sequence[str]] = {}
        if self._start < self._until:
            days = ["-O", "csv", "-b", self._start, "-e", self._until]
            commands = {
                "places": [*self._balance, "--flat", f"not:{_EQUITY}"],
                "left": [*self._balance, "--depth", "0", f"not:{_EQUITY}"],
                "unexplained": [*self._balance, "--depth", "0", _EQUITY],
                "openings": ["register", f"acct:{self._opening}", *days],
                "tagged by hand": [
                    *("register", "tag:^everyday$", f"not:acct:{self._everyday}", *days)
                ],
            }
        if self._books.rules():
            commands["targets"] = self._targets
            commands["values"] = [*self._targets, *self._worth]
        if not commands:
            return {}
        return dict(zip(commands, self._books.outputs(*commands.values()), strict=True))

    def _add_up(
        self, happened: Mapping[str, _Amounts], groups: Sequence[Sequence[str]]
    ) -> list[_Amounts]:
        """What each group of places comes to. hledger is only asked about more than one."""
        several = [group for group in groups if len(group) > 1]
        commands = [[*self._balance, "--depth", "0", f"acct:{any_name(g)}"] for g in several]
        answers = iter(self._books.outputs(*commands) if commands else ())
        return [
            _together(next(answers)) if len(group) > 1 else happened[group[0]] if group else {}
            for group in groups
        ]

    def _outermost(self, targets: set[str]) -> set[str]:
        """hledger adds a target inside another one to it, so they're one."""
        return {
            name for name in targets if not any(above in targets for above in _strictly_above(name))
        }

    def _parts(self, names: list[str], happened: Mapping[str, _Amounts]) -> list[PartOut]:
        names = sorted(names, key=lambda name: (*self._size(happened[name]), name))
        return [PartOut(id=name, actual=self._total(happened[name])) for name in names]

    def _target(
        self, name: str, amounts: _Amounts, values: _Amounts, actual: _Amounts
    ) -> TargetOut:
        value = self._total(values)
        ours = [rule for rule in self._rules if rule.account == name]
        rule = ours[0] if len(ours) == 1 else None
        meant = {rule.asset: rule.number.copy_negate()} if rule and rule.number else {}
        if len(amounts) == 1:
            [(asset, quantity)] = amounts.items()
        elif amounts and not value.missing:
            asset, quantity = self._main, Decimal(value.value or 0)
        else:
            asset = min(amounts, key=self._by_name) if amounts else rule.asset if rule else ""
            quantity = amounts.get(asset, Decimal(0))
        return TargetOut(
            amount=AmountOut(asset=asset or self._main, quantity=plain(quantity)),
            value=value,
            left=self._left(value, self._total(actual)),
            only_month=rule is not None and rule.only_month,
            by_hand=rule is None or amounts != meant,
        )

    def _left(self, target: TotalOut, actual: TotalOut) -> TotalOut:
        """The one number that hledger has no report for. It's of two that hledger gave."""
        value = None
        if target.value is not None and actual.value is not None:
            value = plain(difference(Decimal(target.value), Decimal(actual.value)))
        missing = sorted({*target.missing, *actual.missing}, key=self._by_name)
        return TotalOut(value=value, missing=missing)

    def _direction(
        self, name: str, target: _Amounts | None, actual: _Amounts
    ) -> Literal["in", "out"]:
        sign = self._sign(target or {}) or self._sign(actual)
        if not sign:
            sign = 1 if name.casefold().startswith("income:") else -1
        return "in" if sign > 0 else "out"

    def _sign(self, amounts: _Amounts) -> int:
        """1 for money in, -1 for money out, 0 for neither. What has no price only decides alone."""
        for asset in (self._main, *sorted(amounts, key=self._by_name)):
            if amount := amounts.get(asset):
                return 1 if amount > 0 else -1
        return 0

    def _size(self, amounts: _Amounts) -> tuple[bool, Decimal]:
        """Sorts the largest first, and what has no price last."""
        value = amounts.get(self._main, Decimal(0))
        return bool(amounts) and not value, -abs(value)

    def _by_name(self, asset: str) -> tuple[bool, str, str]:
        name = self._assets.get(asset, {}).get("name") or asset
        return asset != self._main, name.casefold(), asset

    def _total(self, amounts: _Amounts) -> TotalOut:
        """What has no price is still in its own asset."""
        missing = sorted(amounts.keys() - {self._main}, key=self._by_name)
        value = amounts.get(self._main)
        nothing_valued = missing and value is None
        return TotalOut(
            value=None if nothing_valued else plain(value or Decimal(0)), missing=missing
        )

    def _query(self, line: str, targets: set[str]) -> str:
        """Finds the transactions behind a line in the Transactions search."""
        known = self._places.all | {line}
        whole = {name for name in known if self._places.line_of(name, targets) == line}
        under = {name for name in self._books.names().accounts if line in _strictly_above(name)}
        if under and under <= whole:
            pattern = any_name(sorted(whole - under - {line}), above=[line])
        else:
            pattern = any_name(sorted(whole))
        return self._search(pattern)

    def _search(self, accounts: str) -> str:
        # What `tomorrow` means would depend on when and where the search is used. In a month to
        # come this range ends before it starts, so hledger finds nothing.
        days = month_text(self._month) if self._is_over else f"{self._start}..{self._until}"
        everyday = (
            "any:tag:^everyday$" if self._is_tag_exact else f"any:{_in_quotes(self._everyday)}"
        )
        without = f" not:any:{_in_quotes(self._opening)}" if self._has_openings else ""
        return f'date:{days} acct:"{accounts}" {everyday}{without}'


def set_target(books: Books, body: TargetIn) -> None:
    """Set or remove what a place should come to, in one month or from one on."""
    with books.write("Set a target") as draft:
        main = main_asset(draft.assets())
        if main is None:
            raise ConflictError(_NO_MAIN_ASSET)
        places = Places(draft.names().accounts, draft.accounts())
        title = places.title(body.id)
        if body.id in places.everyday:
            raise DomainValidationError(
                f"{title} is an everyday account. Money that moves in it is what the budget counts."
            )
        if category := places.shown_under.get(body.id):
            raise ConflictError(
                f"The budget shows {title} under {places.title(category)}. Set the target there."
            )
        if body.id not in places.targetable:
            raise DomainValidationError("There's no category or account of that name to budget for")

        month = month_number(body.month)
        months = Months(month, month + 1 if body.only_month else None)
        rules = draft.rules()
        current = _refuse_if_in_the_way(places, rules, body.id, months, body.amount is not None)
        asset = current.asset if current else main
        # In a rule as in the books, what a category gets is positive.
        amount = Decimal(body.amount or 0)
        target = (
            None if body.amount is None else (amount.copy_negate() if amount else amount, asset)
        )

        when = f"{'only in' if body.only_month else 'from'} {_first(month):%B %Y}"
        when += "" if body.only_month else " on"
        draft.message = (
            f"Remove the target for {title} {when}"
            if body.amount is None
            else f"Set the target for {title} to {body.amount} {asset} {when}"
        )
        _change_and_confirm(draft, places, rules, body.id, months, target)


def has_target(rules: Iterable[Rule], name: str, month: int) -> bool:
    """Whether an account, or one under it, has a target of its own in a month or later."""
    return any(
        name in and_above(account)
        for rule in rules
        if rule.months.overlaps(Months(month))
        for account in _accounts_of(rule)
    )


def _changing(rules: Iterable[Rule], name: str, months: Months) -> list[Months]:
    """The months that a new target is for. A later one that was set by itself stays as it is."""
    if months.end is not None:
        return [months]
    return months.without(
        rule.months
        for rule in rules
        if isinstance(rule, MonthlyRule)
        and rule.account == name
        and rule.only_month
        and rule.months.first > months.first
    )


def _refuse_if_in_the_way(
    places: Places, rules: Iterable[Rule], name: str, months: Months, is_set: bool
) -> MonthlyRule | None:
    """The place's own target in the first month, if nothing keeps it from being changed."""
    current = [
        rule
        for rule in rules
        if isinstance(rule, MonthlyRule) and rule.account == name and months.first in rule.months
    ]
    by_hand = [
        rule for rule in rules if not isinstance(rule, MonthlyRule) and name in rule.accounts
    ]
    if len(current) > 1 or any(rule.months.overlaps(months) for rule in by_hand):
        raise ConflictError(
            f"The target for {places.title(name)} was written by hand in budget.journal, in "
            "another form than the app uses. Change it there."
        )
    if is_set:
        changing = _changing(rules, name, months)
        for rule in rules:
            for other in _accounts_of(rule):
                is_around = other in places.around(name) or name in places.around(other)
                if other == name or not is_around or not places.is_place(other):
                    continue
                if any(rule.months.overlaps(part) for part in changing):
                    raise ConflictError(
                        f"{places.title(other)} has a target in the same months. "
                        f"Remove that one before setting one for {places.title(name)}."
                    )
    return current[0] if current else None


def _change_and_confirm(
    draft: Draft,
    places: Places,
    rules: Iterable[Rule],
    name: str,
    months: Months,
    target: tuple[Decimal, str] | None,
) -> None:
    """Change the rules, and have hledger say that only this target changes, and as meant."""
    first, end = months.first - _MONTHS_BEFORE, months.first + _MONTHS_AFTER
    question = [
        *("balance", "--budget", "-M", "-E", "-N", "any:acct:^$", "-O", "csv", "--layout", "bare"),
        *exactly(draft.names().assets),
        *("-b", _first_day(first), "-e", _first_day(end)),
    ]
    changing = _changing(rules, name, months)
    # hledger adds a target to the ones around it.
    around = {
        other
        for rule in rules
        for other in _accounts_of(rule)
        if other != name and (other in places.around(name) or name in places.around(other))
    }
    before: dict[tuple[str, str], list[Decimal]] = {}

    def judge(answers: list[str]) -> None:
        meant = dict(before)
        nothing = [Decimal(0)] * (end - first)
        for asset in {asset for account, asset in before if account == name} | (
            {target[1]} if target else set()
        ):
            wanted = target[0] if target and target[1] == asset else Decimal(0)
            meant[name, asset] = [
                wanted if any(month in part for part in changing) else number
                for month, number in enumerate(meant.get((name, asset), nothing), first)
            ]
        found = _by_month(answers[0])
        for key in meant.keys() | found.keys():
            is_judged = key[0] not in around and not (around and key[0] == name)
            if is_judged and found.get(key, nothing) != meant.get(key, nothing):
                raise DomainValidationError(
                    f"hledger wouldn't read the target for {places.title(name)} as it's meant, or "
                    "would change another one. Look in budget.journal, and at `alias`, "
                    "`apply account` and `decimal-mark` lines."
                )

    draft.confirm(question, judge=lambda answers: before.update(_by_month(answers[0])))
    draft.set_monthly(name, months, target)
    draft.confirm(question, judge=judge)


def _accounts_of(rule: Rule) -> tuple[str, ...]:
    return (rule.account,) if isinstance(rule, MonthlyRule) else rule.accounts


def _by_account(output: str) -> dict[str, _Amounts]:
    found: defaultdict[str, _Amounts] = defaultdict(dict)
    for row in table(output):
        if amount := Decimal(row["balance"]):
            found[row["account"]][row["commodity"]] = amount
    return dict(found)


def _together(output: str) -> _Amounts:
    """The amounts of a report with `--depth 0`, which has everything in one."""
    amounts = [(row["commodity"], Decimal(row["balance"])) for row in table(output)]
    return {asset: amount for asset, amount in amounts if amount}


def _targets(output: str) -> dict[str, _Amounts]:
    """The targets in a budget report of one month."""
    found: defaultdict[str, _Amounts] = defaultdict(dict)
    for (name, asset), [amount] in _by_month(output).items():
        if amount and name != "Total:":
            found[name][asset] = amount
    return dict(found)


def _by_month(output: str) -> dict[tuple[str, str], list[Decimal]]:
    """The targets in a budget report, which has them in every second column."""
    return {(name, asset): list(map(Decimal, row[1::2])) for name, asset, *row in rows(output)}


def _strictly_above(name: str) -> list[str]:
    return list(and_above(name))[1:]


def _topmost(names: Iterable[str]) -> list[str]:
    """Those that aren't under another one of them."""
    known = set(names)
    return sorted(name for name in known if known.isdisjoint(_strictly_above(name)))


def _in_quotes(accounts: str) -> str:
    """A term inside `any:` in a search. hledger needs the double quotes, and the search takes
    the single ones away. An apostrophe within a word is fine between those."""
    pattern = re.sub(r"(?<!\w)'|'(?!\w)", ".", accounts)
    return f"'\"acct:{pattern}\"'"


def _first(month: int) -> date:
    return date.fromisoformat(_first_day(month))


def _first_day(month: int) -> str:
    return f"{month_text(month)}-01"
