"""The `~` rules that say what a month should come to, and changing the ones the app writes.

The app writes one form, for one account or category at a time:

    ~ monthly from 2026-11 to 2027-03  ; only-this-month:
        (Expenses:Food)  600.00 USD

The end isn't included, and is left out when there is none. The tag marks a month that was set by
itself. Any other rule is by hand: it's read only for the accounts and the months it's about.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import combinations

from .journal import Block, Document, tags, with_tags

BUDGET = "budget.journal"
_ONLY_MONTH = "only-this-month"

_MONTH = r"(\d{4})[-/.](\d{1,2})"
_FIRST_DAY = r"(?:[-/.]0?1)?(?!\S)"
_MONTHLY_RE = re.compile(
    rf"(~\s*monthly\s+)from\s+{_MONTH}{_FIRST_DAY}(?:\s+to\s+{_MONTH}{_FIRST_DAY})?(?=\s*$|\s*;|\s\s)"
)
_SYMBOL = r'"[^"]*"|[^\s\d.,;+"@={}()*-]+'
_NUMBER = r"\d[\d.,]*|[.,]\d+"
_TARGET_RE = re.compile(
    r"(?P<start>\s+\((?P<account>[^\s;].*?)\)(?:\s\s+|\t\s*))"
    rf"(?P<amount>(?P<sign>-?)(?P<number>{_NUMBER})\s?(?P<symbol>{_SYMBOL})"
    rf"|(?P<left_sign>-?)(?P<left_symbol>{_SYMBOL})\s?(?P<left_number>-?(?:{_NUMBER})))"
    r"(?P<end>\s*(?:;.*)?)"
)
_POSTING_RE = re.compile(r"\s+(?:[*!]\s*)?([^\s;].*?)(?=\s\s|\t|\s*$)")
_BOUND_RE = re.compile(
    r"\b(from|since|to|until)\s+(\d{4})(?:[-/.](\d{1,2}))?(?:[-/.](\d{1,2}))?(?![^\s;])",
    re.IGNORECASE,
)


def month_number(text: str) -> int:
    """A month such as 2026-12, as a number that counts months."""
    year, month = text.split("-")
    return int(year) * 12 + int(month) - 1


def month_text(month: int) -> str:
    return f"{month // 12:04d}-{month % 12 + 1:02d}"


@dataclass(frozen=True)
class Months:
    """The months from one on until another, which isn't included. There may be no end."""

    first: int
    end: int | None = None

    def __contains__(self, month: int) -> bool:
        return self.first <= month and (self.end is None or month < self.end)

    def overlaps(self, other: Months) -> bool:
        return (other.end is None or self.first < other.end) and (
            self.end is None or other.first < self.end
        )

    def without(self, others: Iterable[Months]) -> list[Months]:
        left = [self]
        for other in others:
            left = [part for months in left for part in months._minus(other)]
        return left

    def _minus(self, other: Months) -> Iterator[Months]:
        if not self.overlaps(other):
            yield self
            return
        if self.first < other.first:
            yield Months(self.first, other.first)
        if other.end is not None and (self.end is None or other.end < self.end):
            yield Months(other.end, self.end)


@dataclass(frozen=True)
class MonthlyRule:
    """A rule as the app writes it. The number has the sign that it has in the file."""

    account: str
    months: Months
    number: Decimal
    asset: str
    only_month: bool


@dataclass(frozen=True)
class OtherRule:
    """A rule written by hand in another form, and the months it may be about."""

    accounts: tuple[str, ...]
    months: Months


type Rule = MonthlyRule | OtherRule


def read_rules(documents: Mapping[str, Document]) -> list[Rule]:
    return [found.rule for found in _find_rules(documents)]


@dataclass(eq=False)
class _Found:
    file: str
    block: Block
    rule: Rule


def _find_rules(documents: Mapping[str, Document]) -> list[_Found]:
    marks = {
        block.key[1]: "," if block.has_decimal_comma else "."
        for document in documents.values()
        for block in document.blocks
        if block.key and block.key[0] == "commodity" and block.has_example
    }
    return [
        _Found(file, block, _read_monthly(block.text, marks) or _read_other(block.text))
        for file, document in documents.items()
        for block in document.blocks
        if block.text.startswith("~")
    ]


def _read_monthly(text: str, decimal_marks: Mapping[str, str]) -> MonthlyRule | None:
    """`decimal_marks` has the one of each asset with a `commodity` directive that shows it."""
    header, *lines = text.split("\n")
    postings = [line for line in lines if not line.lstrip().startswith(";")]
    dates = _MONTHLY_RE.match(header)
    target = _TARGET_RE.fullmatch(postings[0].rstrip()) if len(postings) == 1 else None
    if not dates or not target:
        return None
    _, year, month, end_year, end_month = dates.groups()
    if not all(1 <= int(number) <= 12 for number in (month, end_month) if number):
        return None
    first = month_number(f"{year}-{month}")
    end = month_number(f"{end_year}-{end_month}") if end_year else None
    symbol = (target["symbol"] or target["left_symbol"]).strip('"')
    written = target["left_sign"] or "" if target["left_number"] else target["sign"]
    number = _read_number(
        written + (target["left_number"] or target["number"]), decimal_marks.get(symbol)
    )
    if number is None or (end is not None and end <= first):
        return None
    return MonthlyRule(
        account=target["account"],
        months=Months(first, end),
        number=number,
        asset=symbol,
        only_month=_ONLY_MONTH in tags(text),
    )


def _read_number(text: str, decimal_mark: str | None) -> Decimal | None:
    """The number as hledger reads it. The asset's own mark matters only if there's just one."""
    marks = re.findall(r"[.,]", text)
    if len(set(marks)) > 1:
        decimal_mark = marks[-1]  # 1,500.00
    elif len(marks) > 1:
        decimal_mark = None  # 1,500,000
    elif marks and decimal_mark is None:
        decimal_mark = marks[0]  # 1,500 is one and a half
    whole, _, fraction = text.partition(decimal_mark) if decimal_mark else (text, "", "")
    if not re.fullmatch(r"-?(?:\d+(?:[.,]\d+)*)?", whole) or not re.fullmatch(r"\d*", fraction):
        return None
    return Decimal(f"{re.sub('[.,]', '', whole)}.{fraction}0")


def _read_other(text: str) -> OtherRule:
    """What it's about at most: every month between its dates, or any month if they're unclear."""
    header, *lines = text.split("\n")
    accounts = []
    for line in lines:
        if match := _POSTING_RE.match(line):
            name = match[1]
            is_virtual = name[0] in "([" and name[-1] in ")]"
            accounts.append(name[1:-1] if is_virtual else name)
    first, end = 0, None
    for word, year, month, day in _BOUND_RE.findall(re.split(r"\s\s|;", header[1:].strip())[0]):
        if month and not 1 <= int(month) <= 12:
            continue
        bound = month_number(f"{year}-{month or 1}")
        if word.lower() in ("from", "since"):
            first = bound
        else:
            end = bound + (day not in ("", "1", "01"))
    return OtherRule(tuple(accounts), Months(first, end))


def set_monthly(
    documents: Mapping[str, Document],
    editable: Callable[[str], Document],
    account: str,
    months: Months,
    target: tuple[Decimal, str] | None,
    write_amount: Callable[[Decimal, str], str],
) -> None:
    """Make this the account's target from a month on, or in one month by itself.

    From a month on, each later month that was set by itself keeps what it has. Without a target
    there's none in these months. Only this account's rules in the app's form change, and in those
    only what has to. If all these months have this target already, set the same way, nothing does.
    """
    only_month = months.end is not None
    own = [
        _Own(found, found.rule)
        for found in _find_rules(documents)
        if isinstance(found.rule, MonthlyRule) and found.rule.account == account
    ]
    kept = [
        o
        for o in own
        if not only_month and o.rule.only_month and o.rule.months.first > months.first
    ]
    changing = months.without(o.rule.months for o in kept)
    if target and _is_set(own, changing, target, only_month):
        return
    added: list[tuple[int, str]] = []  # each with its first month
    for one in own:
        if one not in kept:
            parts = one.rule.months.without(changing)
            one.left = parts[0] if parts else None
            added += [(part.first, with_months(one.text, part)) for part in parts[1:]]

    for part in changing if target else ():
        assert target
        if _reuse(own, part, target, only_month, write_amount):
            continue
        text = with_months(f"~ monthly\n    ({account})  {write_amount(*target)}", part)
        added.append((part.first, with_tags(text, {_ONLY_MONTH: ""}) if only_month else text))

    _apply(own, sorted(added), editable)


@dataclass(eq=False)
class _Own:
    """One of the account's rules, and what becomes of it."""

    found: _Found
    rule: MonthlyRule
    left: Months | None = field(init=False)  # the months it keeps
    instead: str | None = field(init=False, default=None)  # its text, if it says something else

    def __post_init__(self) -> None:
        self.left = self.rule.months

    @property
    def text(self) -> str:
        return self.found.block.text

    @property
    def target(self) -> tuple[Decimal, str]:
        return self.rule.number, self.rule.asset

    @property
    def has_comment(self) -> bool:
        """Whether it has words of its own, besides the app's tag."""
        return ";" in with_tags(self.text, {_ONLY_MONTH: None})

    @property
    def new_text(self) -> str | None:
        if self.instead is not None or self.left is None:
            return self.instead
        return self.text if self.left == self.rule.months else with_months(self.text, self.left)


def _is_set(
    own: Sequence[_Own],
    months: Sequence[Months],
    target: tuple[Decimal, str],
    only_month: bool,
) -> bool:
    """Whether each of these months has this target already, set in the same way, and only once."""
    about = [one for one in own if any(one.rule.months.overlaps(part) for part in months)]
    covered = [one.rule.months for one in about]
    return (
        all(one.target == target and one.rule.only_month == only_month for one in about)
        and not any(part.without(covered) for part in months)
        and not any(one.overlaps(other) for one, other in combinations(covered, 2))
    )


def _reuse(
    own: Sequence[_Own],
    part: Months,
    target: tuple[Decimal, str],
    only_month: bool,
    write_amount: Callable[[Decimal, str], str],
) -> bool:
    """Have one of the rules say this, so that it takes no new one, and comments stay."""
    free = [
        one
        for one in own
        if one.left is None and one.instead is None and one.rule.months.overlaps(part)
    ]
    free.sort(key=lambda o: (not o.has_comment, abs(o.rule.months.first - part.first)))
    alike = [o for o in own if o.target == target and not o.rule.only_month and not only_month]
    for one in alike:
        if one in free and one.rule.months == part:
            one.left = part  # it says so already
            return True
    for one in alike if not (free and free[0].has_comment) else ():
        if one.left and one.left.end == part.first:
            one.left = Months(one.left.first, part.end)  # it just goes on
            return True
    for one in free:
        text = one.text if one.rule.months == part else with_months(one.text, part)
        if one.target != target:
            text = _with_amount(text, write_amount(*target))
        if one.rule.only_month != only_month:
            text = with_tags(text, {_ONLY_MONTH: "" if only_month else None})
        one.instead = text
        return True
    return False


def _apply(
    own: Sequence[_Own], added: list[tuple[int, str]], editable: Callable[[str], Document]
) -> None:
    if own:
        # Each after the rule for the months before it. The last goes first, to end up last.
        for first, text in reversed(added):
            earlier = [one for one in own if one.rule.months.first <= first]
            before = max(earlier or own, key=lambda one: one.rule.months.first).found
            # `editable` copies a document the first time, so the block isn't the same object.
            document = editable(before.file)
            index = _index(document, before.block)
            document.insert_apart(index, document.in_own_newlines(text))
    else:
        for _, text in added:
            document = editable(BUDGET)
            document.append(document.in_own_newlines(text), blank_line=True)
    for one in own:
        if one.new_text == one.text:
            continue
        document = editable(one.found.file)
        index = _index(document, one.found.block)
        if one.new_text is None:
            document.remove(index)
        else:
            document.replace(index, one.new_text)


def _index(document: Document, block: Block) -> int:
    return next(i for i, other in enumerate(document.blocks) if other.text == block.text)


def with_months(text: str, months: Months) -> str:
    """The rule for these months."""
    header, *lines = text.split("\n")
    start = f"from {month_text(months.first)}"
    end = "" if months.end is None else f" to {month_text(months.end)}"
    dates = _MONTHLY_RE.match(header)
    header = f"{dates[1]}{start}{end}{header[dates.end() :]}" if dates else f"{header} {start}{end}"
    return "\n".join([header, *lines])


def _with_amount(text: str, amount: str) -> str:
    def changed(line: str) -> str:
        found = None if line.lstrip().startswith(";") else _TARGET_RE.fullmatch(line.rstrip())
        if not found:
            return line
        return f"{found['start']}{amount}{found['end']}{line[len(line.rstrip()) :]}"

    return "\n".join(map(changed, text.split("\n")))
