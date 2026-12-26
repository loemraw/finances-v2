"""Transactions as people see them: what kind they are, what they change, and all their parts.

All of it comes from hledger: which ones a search finds, their order, and every amount.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from itertools import islice

from ..books import Books, exact_name, exactly, id_in_comment, table
from ..money import plain
from ..schemas import (
    AmountOut,
    CategoriesOut,
    CategoryOut,
    PostingOut,
    Review,
    TransactionKind,
    TransactionOut,
    TransactionsOut,
)
from .errors import NotFoundError
from .overview import OWNED
from .search import TO_REVIEW, search_terms

_CATEGORIES = "^(Income|Expenses):"
_CATEGORY_ROOTS = ("Income:", "Expenses:")
_OWNED_RE = re.compile(OWNED, re.IGNORECASE)  # like hledger's queries
_REVIEWS = {"!": Review.TO_REVIEW, "*": Review.REVIEWED}
# In a posting's comment, what gives it another day or id than its transaction.
_APART_RE = re.compile(r"\b(?:date|id):|\[", re.IGNORECASE)

type _Row = dict[str, str]


def is_owned(account: str) -> bool:
    return _OWNED_RE.match(account) is not None


def read_transactions(books: Books, q: str, *, before: str | None, limit: int) -> TransactionsOut:
    """What a search finds, newest first. Of one day, the last one in the books comes first."""
    terms = search_terms(q)
    days = books.days()
    if before is not None and before not in days:
        raise NotFoundError("The transaction this list went on from is gone. Load it again.")
    since = until = None
    if not terms:
        # It's known how far back the page goes, so hledger lists only that. A search has to look
        # at everything anyway, to count what's to review.
        until = days[before] if before is not None else None
        since = _day_of(limit, days.values(), until)
    page = _Page(books, terms, before=before, since=since, until=until)
    if since is not None and len(page.found) <= limit:
        page = _Page(books, terms, before=before, since=None, until=until)

    shown = page.found[:limit]
    return TransactionsOut(
        transactions=page.transactions(shown),
        next=shown[-1].id or None if len(page.found) > limit else None,
        to_review=page.to_review,
        to_review_found=page.to_review_found if terms else page.to_review,
    )


def _day_of(count: int, days: Iterable[str | None], until: str | None) -> str | None:
    """The day to go back to for more than this many. None if there are fewer."""
    known = [day for day in days if day and (until is None or day <= until)]
    # Of the day the page starts on, some or all were on the page before.
    return next(islice(sorted(known, reverse=True), count + known.count(until or ""), None), None)


class _Printed:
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

    @property
    def has_posting_apart(self) -> bool:
        return any(_APART_RE.search(row["posting-comment"]) for row in self.rows)


def _printed(output: str) -> list[_Printed]:
    rows: defaultdict[str, list[_Row]] = defaultdict(list)
    for row in table(output):
        rows[row["txnidx"]].append(row)
    return list(map(_Printed, rows.values()))


class _Page:
    """What hledger says about the transactions since a day, up to the one the page starts after."""

    def __init__(
        self,
        books: Books,
        terms: Sequence[str],
        *,
        before: str | None,
        since: str | None,
        until: str | None,
    ) -> None:
        self._books = books
        self._symbols = books.names().assets
        period = []
        if since or until:
            end = date.fromisoformat(until) + timedelta(days=1) if until else ""
            period = [f"date:{since or ''}..{end}"]
        commands = {
            **_print_commands(self._symbols, [*terms, *period]),
            "changes": _balance(self._symbols, "--flat", "--pivot", "id", *period),
            "to review": ["print", "-O", "csv", TO_REVIEW],
        }
        if before is not None:
            commands["before"] = ["print", "-O", "csv", _with_id(before)]
        self._said = dict(zip(commands, books.outputs(*commands.values()), strict=True))

        self.to_review = len({row["txnidx"] for row in table(self._said["to review"])})
        self.found = _printed(self._said["amounts"])
        self.to_review_found = sum(p.review == Review.TO_REVIEW for p in self.found)
        self.found.sort(key=lambda printed: printed.place, reverse=True)
        if before is not None:
            # Where the page before ended, whether the search still finds that one or not.
            place = min(printed.place for printed in _printed(self._said["before"]))
            self.found = [printed for printed in self.found if printed.place < place]

    def transactions(self, shown: Sequence[_Printed]) -> list[TransactionOut]:
        changes: defaultdict[str, list[AmountOut]] = defaultdict(list)
        for row in table(self._said["changes"]):
            changes[row["account"]].append(_amount(row["commodity"], row["balance"]))
        # A posting with a day or an id of its own is somewhere else in that report.
        if apart := [printed.id for printed in shown if printed.has_posting_apart]:
            commands = [_change_command(self._symbols, entry_id) for entry_id in apart]
            totals = map(_change, self._books.outputs(*commands))
            changes.update(zip(apart, totals, strict=True))
        return _transactions(shown, self._said["costs"], changes)


def _with_id(entry_id: str) -> str:
    return f"tag:^id$={exact_name(entry_id)}"


def _print_commands(symbols: Iterable[str], terms: Sequence[str]) -> dict[str, list[str]]:
    """JSON would take ten times as long, and round the amounts."""
    amounts = ["print", "-O", "csv", *exactly(symbols), *terms]
    return {"amounts": amounts, "costs": [*amounts, "--cost"]}


def _balance(symbols: Iterable[str], *args: str) -> list[str]:
    return ["balance", "-N", "-O", "csv", "--layout", "bare", *exactly(symbols), OWNED, *args]


def _change_command(symbols: Iterable[str], entry_id: str) -> list[str]:
    return _balance(symbols, "--depth", "0", _with_id(entry_id))


def _change(output: str) -> list[AmountOut]:
    """What a transaction changes in own accounts, all of them together."""
    # hledger says 0 for a move between them.
    rows = (row for row in table(output) if Decimal(row["balance"]))
    return [_amount(row["commodity"], row["balance"]) for row in rows]


def transaction_commands(symbols: Iterable[str], entry_id: str) -> list[list[str]]:
    """What to ask hledger about a single transaction. `read_transaction` reads the answers."""
    printed = _print_commands(symbols, [_with_id(entry_id)])
    return [*printed.values(), _change_command(symbols, entry_id)]


def read_transaction(answers: Sequence[str], entry_id: str) -> TransactionOut:
    amounts, costs, change = answers
    found = [printed for printed in _printed(amounts) if printed.id == entry_id]
    if not found:
        raise NotFoundError("There's no such transaction.")
    return _transactions(found, costs, {entry_id: _change(change)})[0]


def _transactions(
    shown: Sequence[_Printed], costs: str, changes: Mapping[str, list[AmountOut]]
) -> list[TransactionOut]:
    costs_of = {printed.place: printed.rows for printed in _printed(costs)}
    today = str(date.today())
    found = []
    for printed in shown:
        first, entry_id = printed.rows[0], printed.id
        rows = zip(printed.rows, costs_of[printed.place], strict=True)
        postings = [_posting(row, cost) for row, cost in rows]
        names = dict.fromkeys(posting.account for posting in postings)
        own = [name for name in names if is_owned(name)]
        categories = [name for name in names if not is_owned(name)]
        change = changes.get(entry_id, [])
        payee, _, note = first["description"].partition("|")
        found.append(
            TransactionOut(
                id=entry_id,
                date=first["date"],
                payee=payee.strip(),
                note=note.strip() or None,
                review=printed.review,
                upcoming=first["date"] > today,
                kind=_kind(change, own, categories),
                change=change,
                accounts=own,
                categories=categories,
                postings=postings,
            )
        )
    return found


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
    return PostingOut(
        # A virtual posting's account is in brackets.
        account=account[1:-1] if account[0] in "([" else account,
        amount=_amount(row["commodity"], row["amount"]),
        cost=paid,
        note=row["posting-comment"].strip() or None,
    )


def _amount(asset: str, number: str) -> AmountOut:
    return AmountOut(asset=asset, quantity=plain(Decimal(number)))


def read_categories(books: Books) -> CategoriesOut:
    [counts] = books.outputs(["balance", _CATEGORIES, "--count", "--flat", "-N", "-O", "csv"])
    used = {row["account"]: int(row["balance"]) for row in table(counts)}
    return CategoriesOut(
        categories=[
            CategoryOut(id=name, used=used.get(name, 0))
            for name in categories_among(books.names().declared_accounts)
        ]
    )


def categories_among(names: Iterable[str]) -> list[str]:
    found = {name for name in names if name.startswith(_CATEGORY_ROOTS)}
    return sorted(found, key=lambda name: (name.casefold(), name))
