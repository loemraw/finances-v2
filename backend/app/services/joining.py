"""Joining two transactions that are the halves of one move between own accounts.

A sync does this by itself where nothing else is possible (see `bank_books`). This is for when a
person has to say so.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..books import Books, Draft, Entry, Parts, parts_of, with_comments, with_own_id
from ..money import plain
from ..schemas import HalvesOut, JoinIn, Review, TransactionOut
from .accounts import accounts_in
from .bank_books import named_move
from .bank_journal import FILE, BankJournal, Sent, fingerprint
from .bank_text import for_a_line
from .errors import ConflictError, DomainValidationError, NotFoundError
from .overview import Identity, is_category, is_owned
from .places import Updates, balances_commands, choose_place, keep_balances
from .transaction_edits import MARKS, confirm_reading, titled
from .transactions import read_days, read_transaction, transaction_commands

_MOST_DAYS_APART = timedelta(days=10)
_MOST_SHOWN = 5
_WOULD_CHANGE = "Joining these would change"


@dataclass(frozen=True)
class _Half:
    """A transaction between an own account and a category, which is all there is to it."""

    transaction: TransactionOut
    parts: Parts
    account: str
    asset: str
    amount: Decimal

    @property
    def day(self) -> date:
        return date.fromisoformat(self.transaction.date)

    def fits(self, other: _Half) -> bool:
        """Whether the two could be one move."""
        return (
            self.account != other.account
            and self.asset == other.asset
            and self.amount == other.amount.copy_negate()
            and abs(self.day - other.day) <= _MOST_DAYS_APART
        )


def _half(transaction: TransactionOut) -> _Half | None:
    """None if it isn't half of a move, or if it says something that a move couldn't."""
    postings = transaction.postings
    parts = parts_of(transaction.text)
    own = [posting for posting in postings if is_owned(posting.account)]
    if (
        len(own) != 1
        or len(postings) != 2
        or not any(is_category(posting.account) for posting in postings)
        or any(posting.cost for posting in postings)
        or own[0].amount.quantity == "0"
        # Such as an alias, a mark or brackets.
        or [part.account for part in parts.postings] != [posting.account for posting in postings]
        # What the account had then, a lot, or a second date.
        or any(set("={@") & set(part.amount) for part in parts.postings)
        or "=" in parts.date
    ):
        return None
    amount = own[0].amount
    return _Half(transaction, parts, own[0].account, amount.asset, Decimal(amount.quantity))


def read_halves(books: Books, entry_id: str) -> HalvesOut:
    """What could be the other half of this one, the closest first."""
    return books.at_once(lambda: _read_halves(books, entry_id))


def _read_halves(books: Books, entry_id: str) -> HalvesOut:
    books.entry(entry_id)  # raises if it's gone
    written = books.days().get(entry_id)
    if written is None:
        return HalvesOut(transactions=[])
    day = date.fromisoformat(written)
    around = read_days(books, day - _MOST_DAYS_APART, day + _MOST_DAYS_APART)
    halves = [half for half in map(_half, around) if half]
    this = next((half for half in halves if half.transaction.id == entry_id), None)
    if this is None:
        return HalvesOut(transactions=[])
    fitting = sorted(filter(this.fits, halves), key=lambda half: abs(half.day - this.day))
    return HalvesOut(transactions=[half.transaction for half in fitting[:_MOST_SHOWN]])


def join(books: Books, entry_id: str, body: JoinIn) -> TransactionOut:
    """Write the move in the place of the one where the money left, and take out the other."""
    with books.plainly(), books.write("Join two transactions") as draft:
        texts = [
            draft.unchanged(entry_id, body.expected).text,
            _other_unchanged(draft, body).text,
        ]
        assets = draft.names().assets
        ids = [entry_id, body.other]
        commands = [transaction_commands(assets, some_id) for some_id in ids]
        *answers, has, has_later = draft.outputs(
            *commands[0], *commands[1], *balances_commands(assets)
        )
        this, other = (
            _half(read_transaction(said, some_id, text))
            for said, some_id, text in zip((answers[:2], answers[2:]), ids, texts, strict=True)
        )
        if not this or not other or not this.fits(other):
            raise DomainValidationError("These aren't the two halves of a move.")
        halves = left, arrived = sorted((this, other), key=lambda half: half.amount)
        move_id, was, gone = left.transaction.id, left.transaction.text, arrived.transaction
        draft.message = f"Join {titled(was)} and {titled(gone.text)} into a move"

        journal = BankJournal(draft.read(FILE))
        lines = [journal.of_entry(half.transaction.id) for half in halves]
        accounts = accounts_in(draft)
        # The day of the first one, as in a sync, or else of the other one.
        days = sorted(half.day for half in halves)
        updates = Updates(draft, [half.account for half in halves], days[0])
        around = [updates.around(half.transaction.id, half.account, half.asset) for half in halves]
        day, place = choose_place(days, around, accounts, refuse=_WOULD_CHANGE)
        text = _compose(draft, day, halves, lines, accounts)
        draft.replace(move_id, with_own_id(text, move_id), expected=was)
        if not place.has(updates.number_of(move_id)):
            draft.move(move_id, **place.ids)
        draft.delete(gone.id, expected=gone.text)
        if any(lines):
            _tell_banks(journal, move_id, text, halves, lines)
            draft.put(FILE, journal.text())

        meant = {(half.account, half.asset, plain(half.amount)) for half in halves}
        review = _review_of(halves)

        def is_as_meant(found: TransactionOut) -> bool:
            posted = [(p.account, p.amount.asset, p.amount.quantity) for p in found.postings]
            return len(posted) == 2 and set(posted) == meant and found.review == review

        first, last = days
        because = (
            f", because one of them is on {last}, which is still to come. Join them then"
            if first <= date.today() < last
            else ""
        )
        keep_balances(
            draft, [has, has_later], assets, accounts, refuse=_WOULD_CHANGE, because=because
        )
        joined = confirm_reading(draft, assets, move_id, is_as_meant)
    return joined[0]


def _other_unchanged(draft: Draft, body: JoinIn) -> Entry:
    """The same for the other half. Raises with a message that says that it is that one."""
    try:
        return draft.unchanged(body.other, body.other_expected)
    except ConflictError:
        raise ConflictError(
            "The other half changed since you opened it. Look at it again first."
        ) from None
    except NotFoundError:
        raise NotFoundError("The other half isn't in your books any more.") from None


def _compose(
    draft: Draft,
    day: date,
    halves: Sequence[_Half],
    lines: Sequence[Sequence[Sent]],
    accounts: Mapping[str, Identity],
) -> str:
    """The same as a sync would write, with what people have added to either of them."""
    left, arrived = halves
    description = named_move(accounts[left.account], accounts[arrived.account])
    notes = dict.fromkeys(filter(None, map(_own_note, halves, lines)))
    codes = ", ".join(dict.fromkeys(half.parts.code for half in halves if half.parts.code))
    if codes:
        description = f"({codes}) {description.removeprefix('() ')}"
    if notes:
        description = f"{description} | {', '.join(notes)}"
    mark = MARKS[_review_of(halves)]
    amount = next(part.amount for part in left.parts.postings if part.account == left.account)
    text = (
        f"{day} {mark}{' ' if mark else ''}{description}\n"
        f"    {left.account}    {amount or draft.amount(left.amount, left.asset)}\n"
        f"    {arrived.account}"
    )
    # What was said about the categories has no place of its own any more.
    general = [comment for half in halves for comment in half.parts.comments] + [
        comment
        for half in halves
        for part in half.parts.postings
        if part.account != half.account
        for comment in part.comments
    ]
    own = [
        [c for part in half.parts.postings if part.account == half.account for c in part.comments]
        for half in (left, arrived)
    ]
    return with_comments(text, [general, *own])


def _own_note(half: _Half, lines: Sequence[Sent]) -> str | None:
    """Its note, unless that's only how the bank described it."""
    note = half.transaction.note
    return None if note in {for_a_line(sent.description) for sent in lines} else note


def _review_of(halves: Sequence[_Half]) -> Review | None:
    """There's something to review as long as there is in one of them."""
    reviews = {half.transaction.review for half in halves}
    return next(
        (review for review in (Review.TO_REVIEW, Review.REVIEWED) if review in reviews), None
    )


def _tell_banks(
    journal: BankJournal,
    move_id: str,
    text: str,
    halves: Sequence[_Half],
    lines: Sequence[Sequence[Sent]],
) -> None:
    """Have what the banks sent name the move.

    It counts as one that a sync made if both halves are from a bank, with these amounts. After
    connecting an account again, two lines may name the same half, and the later one is current.
    """
    current = [
        [sent for sent in some if (sent.asset, sent.amount) == (half.asset, half.amount)][-1:]
        for half, some in zip(halves, lines, strict=True)
    ]
    for half, some, chosen in zip(halves, lines, current, strict=True):
        for sent in some:
            is_half = all(current) and sent in chosen
            written = fingerprint(text, half.account) if is_half else None
            journal.became(sent, move_id, written)
