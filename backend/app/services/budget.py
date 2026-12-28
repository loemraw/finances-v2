"""Where the money went in a month, and what it was meant to come to.

What counts is the money that crosses the line around the everyday accounts. hledger adds it up,
turned around so that money out is negative. A place is a category, or an account that isn't an
everyday one. A line is a place by itself, or several that belong together.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, localcontext
from itertools import combinations
from typing import Literal

from ..books import (
    Books,
    Draft,
    MonthlyRule,
    Months,
    Rule,
    State,
    any_name,
    exactly,
    month_number,
    month_text,
    rows,
)
from ..money import difference, money_decimals, money_text, plain
from ..schemas import AmountOut, BudgetOut, LineOut, PartOut, TargetIn, TargetOut, TotalOut
from ..validation import MONTH_RE
from .errors import ConflictError, DomainValidationError
from .overview import (
    OPENING,
    UNEXPLAINED,
    and_above,
    needed_main_asset,
)
from .prices import PRICE_PLACES
from .spending import is_income, spending_view
from .tally import (
    EQUITY,
    Amounts,
    Places,
    Tally,
    by_account,
    strictly_above,
    together,
    topmost,
)

# How many months around a new target hledger is asked about, to see that it reads it as meant.
_MONTHS_BEFORE, _MONTHS_AFTER = 12, 25
# How many decimals of an asset count if the books don't say how many it's shown with.
_DECIMALS = 2
# Enough to add up the largest targets without rounding.
_DIGITS = 100

type _Planned = dict[tuple[str, str], list[Decimal]]  # by account and asset, for each month


def read_budget(books: Books, month: str | None) -> BudgetOut:
    today = date.today()
    if month is None:
        month = today.strftime("%Y-%m")
    elif not MONTH_RE.fullmatch(month):
        raise DomainValidationError("The month must be one like 2026-12")
    number = month_number(month)
    return books.at_once(lambda: _Month(books, number, today).read())


class _Month:
    """What hledger says about one month."""

    def __init__(self, books: Books, month: int, today: date) -> None:
        self._books = books
        self._month = month
        self._decimals = books.decimals()
        start, end = _first(month), _first(month + 1)
        self._tally = Tally(books, start, end, today=today)
        self._main = self._tally.main
        self._places = self._tally.places
        rules = [rule for rule in books.rules() if month in rule.months]
        self._rules = [rule for rule in rules if isinstance(rule, MonthlyRule)]
        self._blocked = {
            name for rule in rules for name in _accounts_of(rule) if self._places.is_place(name)
        }
        # Everyday accounts with a target from before they were one. In a rule together with a place
        # they're only the other side of its target.
        self._former = {
            name
            for names in map(_accounts_of, rules)
            if not any(map(self._places.is_place, names))
            for name in names
            if name in self._places.everyday
        }
        # `-M` stretches a report to whole months, so the targets are a question of their own.
        self._targets = [
            *("balance", "--budget", "-M", "-E", "--invert", *self._tally.as_table),
            *("any:acct:^$", "-b", str(start), "-e", str(end)),
        ]

    def read(self) -> BudgetOut:
        said = self._ask()
        self._tally.read(said)
        happened = self._tally.happened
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

        # Nothing counts toward these any more.
        idle = self._former & {*amounts, *(rule.account for rule in self._rules)}

        total = self._tally.total
        groups = [self._tally.ins, self._tally.outs, *members.values()]
        money_in, money_out, *sums = self._tally.add_up(groups)
        members |= {name: [] for name in idle}
        sums += [{} for _ in idle]
        targets |= idle
        lines = []
        outflows = set()
        for (name, parts), actual in zip(members.items(), sums, strict=True):
            if self._tally.sign(actual) < 0:
                outflows.add(name)
            meant = (values.get(name) or amounts.get(name, {})) if name in targets else None
            direction = self._direction(name, meant, actual)
            line = LineOut(
                id=name,
                direction=direction,
                actual=total(actual),
                target=self._target(name, amounts.get(name, {}), values.get(name, {}), actual)
                if name in targets
                else None,
                parts=[] if parts in ([], [name]) else self._parts(parts, happened),
                query=self._query(name, targets - idle),
            )
            size = self._tally.size(actual if meant is None else meant)
            lines.append(((meant is None, direction == "in", *size, name), line))
        equity = {name for name in self._places.equity if OPENING not in and_above(name)}
        unexplained = any_name((), above=topmost(equity or {UNEXPLAINED}))
        ordered = [line for _, line in sorted(lines, key=lambda placed: placed[0])]
        targetable = sorted(self._places.targetable, key=lambda name: (name.casefold(), name))
        return BudgetOut.model_validate(
            {
                "month": month_text(self._month),
                "in": total(money_in),
                "out": total(money_out),
                "left": total(self._tally.left),
                "unexplained": total(together(said.get("unexplained", ""))),
                "unexplained_query": self._tally.search(unexplained),
                "not_shown": self._not_shown(said.get("remainders", "")),
                "lines": ordered,
                "targetable": targetable,
                "spending": spending_view(
                    self._tally,
                    ordered,
                    outflows,
                    targetable,
                    self._blocked,
                    said.get("daily", ""),
                    money_decimals(self._main, self._decimals.get(self._main, _DECIMALS)),
                ),
            }
        )

    def _ask(self) -> dict[str, str]:
        commands = self._tally.questions
        if commands:
            commands |= {
                "unexplained": [*self._tally.balance, "--depth", "0", EQUITY],
                "remainders": self._tally.remainders,
            }
        if self._books.rules():
            commands["targets"] = self._targets
            commands["values"] = [*self._targets, *self._tally.worth]
            if "places" in commands:
                # An inverted price can repeat forever. Keep enough digits to round after
                # grouping, just as the monthly report for each line does.
                commands["daily"] = [
                    *commands["places"],
                    "-D",
                    "-E",
                    "--cumulative",
                    *exactly([self._main], places=PRICE_PLACES),
                ]
        if not commands:
            return {}
        return dict(zip(commands, self._books.outputs(*commands.values()), strict=True))

    def _not_shown(self, output: str) -> TotalOut | None:
        """What the everyday accounts changed by without anything on the other side of it.

        Some transactions balance only once their amounts are rounded, such as 1.234 VTI @ 285.37
        USD for 352.15 USD. That is in every book, and too little to tell.
        """
        remainders = by_account(output)
        in_all = remainders.pop("Total:", {})
        if not (any(map(self._can_tell, remainders.values())) and self._can_tell(in_all)):
            return None
        return self._tally.total(in_all)

    def _can_tell(self, amounts: Amounts) -> bool:
        """Whether there's enough of something to see it."""
        return any(
            abs(amount) >= Decimal(1).scaleb(-self._decimals.get(asset, _DECIMALS))
            for asset, amount in amounts.items()
        )

    def _outermost(self, targets: set[str]) -> set[str]:
        """hledger adds a target inside another one to it, so they're one."""
        return {
            name for name in targets if not any(above in targets for above in strictly_above(name))
        }

    def _parts(self, names: list[str], happened: Mapping[str, Amounts]) -> list[PartOut]:
        names = sorted(names, key=lambda name: (*self._tally.size(happened[name]), name))
        return [PartOut(id=name, actual=self._tally.total(happened[name])) for name in names]

    def _target(self, name: str, amounts: Amounts, values: Amounts, actual: Amounts) -> TargetOut:
        value = self._tally.total(values)
        ours = [rule for rule in self._rules if rule.account == name]
        rule = ours[0] if len(ours) == 1 else None
        meant = {rule.asset: rule.number.copy_negate()} if rule and rule.number else {}
        if len(amounts) == 1:
            [(asset, quantity)] = amounts.items()
        elif amounts and not value.missing:
            asset, quantity = self._main, Decimal(value.value or 0)
        else:
            asset = min(amounts, key=self._tally.by_name) if amounts else rule.asset if rule else ""
            quantity = amounts.get(asset, Decimal(0))
        return TargetOut(
            amount=AmountOut(asset=asset or self._main, quantity=plain(quantity)),
            value=value,
            left=self._left(value, self._tally.total(actual)),
            only_month=rule is not None and rule.only_month,
            by_hand=rule is None or amounts != meant,
        )

    def _left(self, target: TotalOut, actual: TotalOut) -> TotalOut:
        """The one number that hledger has no report for. It's of two that hledger gave."""
        value = None
        if target.value is not None and actual.value is not None:
            value = plain(difference(Decimal(target.value), Decimal(actual.value)))
        missing = sorted({*target.missing, *actual.missing}, key=self._tally.by_name)
        return TotalOut(value=value, missing=missing)

    def _direction(
        self, name: str, target: Amounts | None, actual: Amounts
    ) -> Literal["in", "out"]:
        sign = self._tally.sign(target or {}) or self._tally.sign(actual)
        if not sign:
            sign = 1 if name.casefold().startswith("income:") else -1
        return "in" if sign > 0 else "out"

    def _query(self, line: str, targets: set[str]) -> str:
        """Finds the transactions behind a line in the Transactions search."""
        known = self._places.all | {line}
        whole = {name for name in known if self._places.line_of(name, targets) == line}
        return self._tally.search(self._places.pattern(whole, line))


def set_target(books: Books, body: TargetIn, *, spending: bool = False) -> None:
    """Set or remove what a place should come to, in one month or from one on."""
    with books.write("Change the budget") as draft:
        main = needed_main_asset(draft.assets())
        places = Places(draft.names().accounts, draft.accounts())
        title = places.title(body.id)
        rules = draft.rules()
        # One that's there can always be removed, whatever has become of what it's for.
        if body.amount is not None or not any(body.id in _accounts_of(rule) for rule in rules):
            _refuse_unless_targetable(places, body.id)

        month = month_number(body.month)
        months = Months(month, month + 1 if body.only_month else None)
        current = _refuse_if_in_the_way(places, rules, body.id, months, body.amount is not None)
        asset = current.asset if current else main
        # In a rule as in the books, what a category gets is positive.
        amount = Decimal(body.amount or 0)
        if spending:
            if is_income(body.id):
                raise ConflictError(f"{title} is income. Its budget can't be changed here.")
            if amount > 0:
                raise DomainValidationError("A spending budget can't be for money coming in.")
            changing = _changing(rules, body.id, months)
            # An inactive rule is visible for removal, but later incoming plans are hidden.
            inactive = current if body.id in places.everyday else None
            if any(
                isinstance(rule, MonthlyRule)
                and rule.account == body.id
                and rule is not inactive
                and rule.number < 0
                and any(rule.months.overlaps(part) for part in changing)
                for rule in rules
            ):
                raise ConflictError(
                    f"{title} already has a budget for money coming in during these months. "
                    "Choose months that leave that budget unchanged."
                )
        target = (
            None if body.amount is None else (amount.copy_negate() if amount else amount, asset)
        )

        when = f"{'only in' if body.only_month else 'from'} {_first(month):%B %Y}"
        when += "" if body.only_month else " on"
        if body.amount is None:
            draft.message = f"Remove {title} from the budget {when}"
        else:
            purpose = "money coming in from " if amount > 0 else ""
            draft.message = (
                f"Budget {money_text(amount.copy_abs(), asset)} for {purpose}{title} {when}"
            )
        _change_and_confirm(draft, places, rules, body.id, months, target)


def _refuse_unless_targetable(places: Places, name: str) -> None:
    title = places.title(name)
    if name in places.everyday:
        raise DomainValidationError(
            f"{title} is an everyday account. Money that moves in it is what the budget counts."
        )
    if category := places.shown_under.get(name):
        raise ConflictError(
            f"The budget shows {title} under {places.title(category)}. Budget for it there."
        )
    if name not in places.targetable:
        raise DomainValidationError("There's no category or account of that name to budget for")


def refuse_added_up_targets(after: State, now: State, before: State) -> None:
    """Refuse an undo if a target it brings back would add up with one that's been set since.

    A target covers other months than it did before the later change, so for the books these are two
    entries that have nothing to do with each other.
    """
    today = month_number(f"{date.today():%Y-%m}")

    def new_ones(*others: State) -> list[tuple[int, str, str]]:
        # In between, nothing changes.
        rules = [rule for state in (after, *others) for rule in state.rules]
        months = {today, *(month for r in rules for month in (r.months.first, r.months.end or 0))}
        known: Counter[tuple[int, str, str]] = Counter()
        for other in others:
            known |= _added_up(other, months, today)
        return sorted(_added_up(after, months, today) - known)

    # Most of the time there's no need to know how it was before.
    if not new_ones(now) or not (found := new_ones(now, before)):
        return
    places = Places(after.names, after.accounts)
    _, one, other = found[0]
    if one == other:
        reason = f"{places.title(one)} would be budgeted twice in the same months."
    elif places.shown_under.get(one) == other:
        reason = f"The budget shows {places.title(one)} under {places.title(other)} now."
    else:
        reason = (
            f"Budgeting for {places.title(one)} and {places.title(other)} in the same months "
            "would count some spending twice."
        )
    raise ConflictError(f"{reason} Undo the later change first.")


def _added_up(state: State, months: Iterable[int], today: int) -> Counter[tuple[int, str, str]]:
    """The targets that count twice, and the accounts with one that are shown under a category."""
    places = Places(state.names, state.accounts)
    found: Counter[tuple[int, str, str]] = Counter()
    for month in months:
        names = sorted(
            name
            for rule in state.rules
            if month in rule.months
            for name in set(_accounts_of(rule))
            if places.is_place(name)
        )
        found.update((month, *pair) for pair in combinations(names, 2) if places.add_up(*pair))
        if month >= today:
            found.update(
                (month, account, category)
                for account, category in places.shown_under.items()
                if any(account in and_above(name) for name in names)
            )
    return found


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
            f"The budget for {places.title(name)} was written by hand in budget.journal, in "
            "another form than the app uses. Change it there."
        )
    if is_set:
        changing = _changing(rules, name, months)
        for rule in rules:
            for other in _accounts_of(rule):
                if other == name or not places.is_place(other) or not places.add_up(name, other):
                    continue
                if any(rule.months.overlaps(part) for part in changing):
                    raise ConflictError(
                        f"{places.title(other)} is already in the budget in the same months. "
                        f"Remove it before budgeting for {places.title(name)}."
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
    before: _Planned = {}

    def judge(answers: list[str]) -> None:
        found = _by_month(answers[0])
        accounts = {name} | {account for account, _ in before.keys() | found.keys()}
        assets = {asset for _, asset in before.keys() | found.keys()}
        with localcontext(prec=_DIGITS):
            for asset in assets | ({target[1]} if target else set()):
                wanted = target[0] if target and target[1] == asset else Decimal(0)
                was = zip(
                    _planned(before, name, asset, end - first),
                    _planned_inside(before, name, asset, end - first),
                    strict=True,
                )
                more = [
                    wanted - (number - inside) if any(month in p for p in changing) else Decimal(0)
                    for month, (number, inside) in enumerate(was, first)
                ]
                for account in accounts:
                    meant = _planned(before, account, asset, end - first)
                    if account in and_above(name):
                        meant = [number + extra for number, extra in zip(meant, more, strict=True)]
                    if _planned(found, account, asset, end - first) != meant:
                        raise DomainValidationError(
                            f"hledger wouldn't read the budget for {places.title(name)} as it's "
                            "meant, or would change another one. Look in budget.journal, and at "
                            "`alias`, `apply account` and `decimal-mark` lines."
                        )

    draft.confirm(question, judge=lambda answers: before.update(_by_month(answers[0])))
    draft.set_monthly(name, months, target)
    draft.confirm(question, judge=judge)


def _planned(planned: _Planned, name: str, asset: str, count: int) -> list[Decimal]:
    """What an account and all under it are meant to come to, in each of so many months.

    hledger lists only accounts with a target of their own, each with what's under it.
    """
    return planned.get((name, asset)) or _planned_inside(planned, name, asset, count)


def _planned_inside(planned: _Planned, name: str, asset: str, count: int) -> list[Decimal]:
    """The same without the account's own target."""
    inside = topmost(account for account, _ in planned if name in strictly_above(account))
    rows = [planned[account, asset] for account in inside if (account, asset) in planned]
    return [sum(numbers, Decimal(0)) for numbers in zip(*rows, strict=True)] or [Decimal(0)] * count


def _accounts_of(rule: Rule) -> tuple[str, ...]:
    return (rule.account,) if isinstance(rule, MonthlyRule) else rule.accounts


def _targets(output: str) -> dict[str, Amounts]:
    """The targets in a budget report of one month."""
    found: defaultdict[str, Amounts] = defaultdict(dict)
    for (name, asset), [amount] in _by_month(output).items():
        if name != "Total:":
            # A hand-written rule for zero counts too. Keep its name but no zero asset.
            amounts = found[name]
            if amount:
                amounts[asset] = amount
    return dict(found)


def _by_month(output: str) -> _Planned:
    """The targets in a budget report, which has them in every second column."""
    return {(name, asset): list(map(Decimal, row[1::2])) for name, asset, *row in rows(output)}


def _first(month: int) -> date:
    return date.fromisoformat(_first_day(month))


def _first_day(month: int) -> str:
    return f"{month_text(month)}-01"
