"""Transactions as people see them: what kind they are, what they change, and all their parts.

All of it comes from hledger: which ones a search finds, their order, and every amount.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import islice

from ..books import (
    Books,
    Draft,
    UnreadableError,
    amounts_of,
    any_name,
    exact_name,
    exactly,
    id_in_comment,
    table,
    without_lot,
)
from ..money import plain
from ..schemas import (
    AmountOut,
    CategoriesOut,
    CategoryOut,
    PayeeOut,
    PayeesOut,
    PostingOut,
    ReadingOut,
    ReadPartOut,
    ReadProblemOut,
    Review,
    TransactionKind,
    TransactionOut,
    TransactionsOut,
)
from .errors import NotFoundError
from .overview import is_owned, needed_main_asset
from .prices import worth_then
from .search import TO_REVIEW, search_terms

_CATEGORIES = "^(Income|Expenses):"
_CATEGORY_ROOTS = ("Income:", "Expenses:")
_REVIEWS = {"!": Review.TO_REVIEW, "*": Review.REVIEWED}
_GONE = "The transaction this list went on from is gone. Load it again."
# Enough to add up the largest amounts without rounding.
_DIGITS = 100
# With more, listing all of them is quicker than looking for each.
_MOST_TO_FIND = 200

type _Row = dict[str, str]


def read_transactions(
    books: Books, q: str, *, before: str | None, limit: int, counted: bool = False
) -> TransactionsOut:
    """What a search finds, newest first. Of one day, the last one in the books comes first."""
    if counted:
        return books.at_once(lambda: _read(books, q, before=before, limit=limit, counted=True))
    return _read(books, q, before=before, limit=limit, counted=False)


def _read(
    books: Books, q: str, *, before: str | None, limit: int, counted: bool
) -> TransactionsOut:
    terms = search_terms(q)
    # Read before hledger is asked. If something changes in between, a text is older than what's
    # shown with it, so a save is refused. The other way around, it would go through unseen.
    days, texts = books.days(), books.texts()
    if before is not None and before not in days:
        raise NotFoundError(_GONE)
    parts = find_counted(books, terms) if counted else None
    since = until = None
    if not terms and parts is None:
        # It's known how far back the page goes, so hledger lists only that. A search has to look
        # at everything anyway, to count what's to review.
        until = days[before] if before is not None else None
        since = _day_of(limit, days.values(), until)
    page = _Page(books, terms, parts, before=before, since=since, until=until)
    if since is not None and len(page.found) <= limit:
        page = _Page(books, terms, None, before=before, since=None, until=until)

    shown = page.found[:limit]
    listed = page.transactions(shown, texts)
    total = None
    if parts:
        with localcontext(prec=_DIGITS):
            total = plain(sum(parts.amounts.values(), Decimal(0)))
        for printed, transaction in zip(shown, listed, strict=True):
            transaction.counted = plain(parts.amounts[printed.place[1]])
    return TransactionsOut(
        transactions=listed,
        next=shown[-1].id or None if len(page.found) > limit else None,
        to_review=page.to_review,
        to_review_found=len(page.to_review_found),
        to_review_version=version_of(page.to_review_found, texts),
        counted_total=total,
        counted_count=len(parts.amounts) if parts else None,
    )


@dataclass(frozen=True)
class Counted:
    """The parts that a search finds, and the transactions that they're in."""

    # What the parts come to, by the place of their transaction in the books. What went somewhere is
    # negative, as in the figures that such a search is about.
    amounts: Mapping[int, Decimal]
    found: list[Printed]
    costs: list[Printed]


def find_counted(books: Books | Draft, terms: Sequence[str]) -> Counted:
    main = needed_main_asset(books.assets())
    symbols = books.names().assets
    said, *printed = books.outputs(
        ["register", "-E", "-O", "csv", *exactly(symbols), *worth_then(main), *terms],
        *_print_commands(symbols, terms).values(),
    )
    amounts: defaultdict[int, Decimal] = defaultdict(Decimal)
    missing = {}  # what each is called, by its place
    with localcontext(prec=_DIGITS):
        for row in table(said):
            place = int(row["txnidx"])
            amounts[place] -= amounts_of(row["amount"]).get(main, Decimal(0))
            missing[place] = row["description"]
    found, costs = map(_printed, printed)
    # A part can have a day of its own. `register` goes by that, and `print` by the transaction's.
    for one in found:
        missing.pop(one.place[1], None)
    if missing:
        names = sorted(set(missing.values()))
        them = [f"desc:{any_name(names)}"] if len(names) <= _MOST_TO_FIND else []
        more = books.outputs(*_print_commands(symbols, them).values())
        for known, others in zip((found, costs), map(_printed, more), strict=True):
            known += [one for one in others if one.place[1] in missing]
    return Counted(amounts, [one for one in found if one.place[1] in amounts], costs)


def _day_of(count: int, days: Iterable[str | None], until: str | None) -> str | None:
    """The day to go back to for more than this many. None if there are fewer."""
    known = [day for day in days if day and (until is None or day <= until)]
    # Of the day the page starts on, some or all were on the page before.
    return next(islice(sorted(known, reverse=True), count + known.count(until or ""), None), None)


class Printed:
    """A transaction as `print -O csv` lists it: one row for each amount."""

    def __init__(self, rows: list[_Row]) -> None:
        self.rows = rows
        first = rows[0]
        self.place = first["date"], int(first["txnidx"])
        self.review = _REVIEWS.get(first["status"])
        self._comment = first["comment"]

    @property
    def id(self) -> str:
        return id_in_comment(self._comment) or ""


def _printed(output: str) -> list[Printed]:
    rows: defaultdict[str, list[_Row]] = defaultdict(list)
    for row in table(output):
        rows[row["txnidx"]].append(row)
    return list(map(Printed, rows.values()))


def find_command(symbols: Iterable[str], terms: Sequence[str]) -> list[str]:
    """JSON would take ten times as long, and round the amounts."""
    return ["print", "-O", "csv", *exactly(symbols), *terms]


def to_review_in(output: str) -> list[Printed]:
    """What's to review of what `find_command` found."""
    return to_review_among(_printed(output))


def to_review_among(found: Iterable[Printed]) -> list[Printed]:
    return [printed for printed in found if printed.review == Review.TO_REVIEW]


def version_of(found: Iterable[Printed], texts: Mapping[str, str]) -> str:
    """Stands for these transactions as they are, whatever order they're in."""
    said = sorted((printed.id, texts.get(printed.id, "")) for printed in found)
    return sha256(repr(said).encode()).hexdigest()[:20]


class _Page:
    """What hledger says about the transactions since a day, up to the one the page starts after."""

    def __init__(
        self,
        books: Books,
        terms: Sequence[str],
        counted: Counted | None,
        *,
        before: str | None,
        since: str | None,
        until: str | None,
    ) -> None:
        period = []
        if since or until:
            end = date.fromisoformat(until) + timedelta(days=1) if until else ""
            period = [f"date:{since or ''}..{end}"]
        commands = {"to review": find_command([], [TO_REVIEW])}
        if not counted:
            commands |= _print_commands(books.names().assets, [*terms, *period])
        if before is not None:
            commands["before"] = find_command([], [_with_id(before)])
        said = dict(zip(commands, books.outputs(*commands.values()), strict=True))

        to_review = to_review_in(said["to review"])
        self.to_review = len(to_review)
        self.found = counted.found if counted else _printed(said["amounts"])
        self._costs = counted.costs if counted else _printed(said["costs"])
        # Without a search, `found` may only go back to some day.
        self.to_review_found = to_review_among(self.found) if terms else to_review
        self.found.sort(key=lambda printed: printed.place, reverse=True)
        if before is not None:
            # Where the page before ended, whether the search still finds that one or not.
            places = [p.place for p in _printed(said["before"]) if p.id == before]
            if not places:
                raise NotFoundError(_GONE)
            self.found = [printed for printed in self.found if printed.place < places[0]]

    def transactions(
        self, shown: Sequence[Printed], texts: Mapping[str, str]
    ) -> list[TransactionOut]:
        return _transactions(shown, self._costs, texts)


def _with_id(entry_id: str) -> str:
    """Finds it, and what has a posting with this id. Those are told apart by `Printed.id`."""
    return f"tag:^id$={exact_name(entry_id)}"


def _print_commands(symbols: Iterable[str], terms: Sequence[str]) -> dict[str, list[str]]:
    amounts = find_command(symbols, terms)
    return {"amounts": amounts, "costs": [*amounts, "--cost"]}


def transaction_commands(symbols: Iterable[str], entry_id: str) -> list[list[str]]:
    """What to ask hledger about a single transaction. `read_transaction` reads the answers."""
    return list(_print_commands(symbols, [_with_id(entry_id)]).values())


def read_transaction(answers: Sequence[str], entry_id: str, text: str) -> TransactionOut:
    amounts, costs = answers
    found = [printed for printed in _printed(amounts) if printed.id == entry_id]
    if not found:
        raise NotFoundError("There's no such transaction.")
    return _transactions(found, _printed(costs), {entry_id: text})[0]


def list_commands(symbols: Iterable[str], terms: Sequence[str]) -> list[list[str]]:
    """What to ask hledger to list all that it finds. `read_list` reads the answers."""
    return list(_print_commands(symbols, terms).values())


def read_list(answers: Sequence[str], texts: Mapping[str, str]) -> dict[int, TransactionOut]:
    """Each transaction by its place in the books."""
    found, costs = map(_printed, answers)
    places = [printed.place[1] for printed in found]
    return dict(zip(places, _transactions(found, costs, texts), strict=True))


def read_days(books: Books, first: date, last: date) -> list[TransactionOut]:
    """The transactions from one day up to another, in their order in the books."""
    texts = books.texts()  # first, see `read_transactions`
    period = f"date:{first}..{last + timedelta(days=1)}"
    answers = books.outputs(*list_commands(books.names().assets, [period]))
    return list(read_list(answers, texts).values())


def _transactions(
    shown: Sequence[Printed], costs: Iterable[Printed], texts: Mapping[str, str]
) -> list[TransactionOut]:
    costs_of = {printed.place: printed.rows for printed in costs}
    today = str(date.today())
    found = []
    for printed in shown:
        first = printed.rows[0]
        rows = _with_costs(printed.rows, costs_of[printed.place])
        postings = [_posting(row, cost) for row, cost in rows]
        names = dict.fromkeys(posting.account for posting in postings)
        own = [name for name in names if is_owned(name)]
        categories = [name for name in names if not is_owned(name)]
        change = _change(postings)
        payee, note = _payee_and_note(first["description"])
        found.append(
            TransactionOut(
                id=printed.id,
                date=first["date"],
                payee=payee,
                note=note or None,
                review=printed.review,
                upcoming=first["date"] > today,
                kind=_kind(change, own, categories),
                change=change,
                accounts=own,
                categories=categories,
                postings=postings,
                text=texts.get(printed.id, ""),
            )
        )
    return found


def _payee_and_note(description: str) -> tuple[str, str]:
    payee, _, note = description.partition("|")
    return payee.strip(), note.strip()


def _with_costs(rows: Sequence[_Row], costs: Sequence[_Row]) -> Iterator[tuple[_Row, _Row]]:
    """Each part, and the same part at its cost.

    With `--cost`, hledger leaves out the parts that only say what was exchanged for what, such as
    those in `Equity:Conversion`. They have no cost.
    """
    if len(rows) == len(costs):
        return zip(rows, costs, strict=True)
    left: defaultdict[str, deque[_Row]] = defaultdict(deque)
    for cost in costs:
        left[cost["account"]].append(cost)
    count = Counter(row["account"] for row in rows)
    whole = {account for account, found in left.items() if len(found) == count[account]}
    return (
        (row, left[row["account"]].popleft() if row["account"] in whole else row) for row in rows
    )


def _change(postings: Iterable[PostingOut]) -> list[AmountOut]:
    """What a transaction changes in own accounts, all of them together.

    Asking hledger by its id would also find postings of others with an id of their own.
    """
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)
    with localcontext(prec=_DIGITS):
        for posting in postings:
            if is_owned(posting.account):
                totals[posting.amount.asset] += Decimal(posting.amount.quantity)
    return [
        AmountOut(asset=asset, quantity=plain(total))
        for asset, total in sorted(totals.items())
        if total
    ]


def _kind(
    change: Sequence[AmountOut], own: Collection[str], categories: Collection[str]
) -> TransactionKind:
    if own and not categories and len(change) != 1:
        return TransactionKind.TRADE if change else TransactionKind.MOVE
    if len(change) == 1 and any(name.startswith(_CATEGORY_ROOTS) for name in categories):
        is_less = change[0].quantity.startswith("-")
        return TransactionKind.SPENDING if is_less else TransactionKind.INCOME
    return TransactionKind.OTHER


def _posting(row: _Row, cost: _Row) -> PostingOut:
    """One for each amount, because a posting without one written takes all that's left over."""
    paid = None
    if cost["commodity"] != row["commodity"]:
        paid = _amount(cost["commodity"], cost["amount"].removeprefix("-"))
    account = row["account"]
    if account[0] in "([":  # a virtual posting
        account = account[1:-1]
    return PostingOut(
        account=without_lot(account),
        amount=_amount(row["commodity"], row["amount"]),
        cost=paid,
        note=row["posting-comment"].strip() or None,
    )


def _amount(asset: str, number: str) -> AmountOut:
    return AmountOut(asset=asset, quantity=plain(Decimal(number)))


def read_unsaved(books: Books, text: str, entry_id: str | None) -> ReadingOut:
    """How hledger reads the text of a transaction that someone is still writing."""
    try:
        read = books.read_text(text, entry_id)
    except UnreadableError as exc:
        problem = ReadProblemOut(message=str(exc), line=exc.line)
        return ReadingOut(review=None, parts=[], problem=problem)
    parts = [
        ReadPartOut(
            line=posting.line,
            account=posting.account,
            amounts=[
                AmountOut(asset=asset, quantity=plain(number)) for asset, number in posting.amounts
            ],
            is_rest=posting.is_rest,
            is_new=posting.is_new,
        )
        for posting in read.postings
    ]
    return ReadingOut(review=_REVIEWS.get(read.mark), parts=parts, problem=None)


def read_categories(books: Books) -> CategoriesOut:
    [counts] = books.outputs(["balance", _CATEGORIES, "--count", "--flat", "-N", "-O", "csv"])
    used = {row["account"]: int(row["balance"]) for row in table(counts)}
    return CategoriesOut(
        categories=[
            CategoryOut(id=name, used=used.get(name, 0))
            for name in categories_among(books.names().declared_accounts)
        ]
    )


def read_payees(books: Books) -> PayeesOut:
    """Everyone that transactions are with, the most used first."""
    [listed] = books.outputs(["print", "-O", "csv"])
    # A transaction has several rows, and all of them say the same.
    described = {row["txnidx"]: row["description"] for row in table(listed)}
    used = Counter(_payee_and_note(description)[0] for description in described.values())
    del used[""]
    found = sorted(used.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))
    return PayeesOut(payees=[PayeeOut(name=name, used=count) for name, count in found])


def categories_among(names: Iterable[str]) -> list[str]:
    found = {name for name in names if name.startswith(_CATEGORY_ROOTS)}
    return sorted(found, key=lambda name: (name.casefold(), name))
