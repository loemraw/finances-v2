"""Adding and changing transactions. Each function is one entry in the books' history."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from decimal import Decimal

from ..books import Books, Draft, Names, posted_accounts, refuse_lost, table, without_lot
from ..money import plain
from ..schemas import (
    EntryOut,
    Review,
    TransactionCreateIn,
    TransactionOut,
    TransactionUpdateIn,
)
from .accounts import checked
from .errors import ConflictError, DomainValidationError
from .overview import is_owned, main_asset
from .register import read_entry
from .search import TO_REVIEW, search_terms
from .transactions import (
    categories_among,
    find_command,
    find_counted,
    read_transaction,
    to_review_among,
    to_review_in,
    transaction_commands,
    version_of,
)

MARKS = {Review.TO_REVIEW: "!", Review.REVIEWED: "*", None: ""}
_ROOT_RE = re.compile("^(Income|Expenses):")
_ANOTHER_WAY = (
    "hledger reads this transaction differently than the app, because of something else in the "
    "books, such as an alias or a `decimal-mark` line. Change its text instead."
)


def add_transaction(books: Books, body: TransactionCreateIn) -> TransactionOut:
    payee = checked(_single_spaced(body.payee), "The payee")
    note = checked(_single_spaced(body.note), "The note") if body.note else None
    if "|" in payee:
        raise DomainValidationError("The payee can't contain “|”, because the note starts there.")
    if payee.startswith("("):
        raise DomainValidationError("The payee can't start with a bracket.")
    if (body.category is None) == (body.to_account is None):
        raise DomainValidationError("Choose either a category or a second account.")
    amount = Decimal(body.amount)
    if body.to_account is not None:
        if amount < 0:
            raise DomainValidationError(
                "The amount of a move can't be negative. Switch the accounts instead."
            )
        if body.to_account == body.account:
            raise DomainValidationError("Choose two different accounts.")
        amount = amount.copy_negate()  # a plain minus would round

    with books.plainly(), books.write(f"Add {payee} ({body.date})") as draft:
        names = draft.names()
        for account in filter(None, (body.account, body.to_account)):
            if not is_owned(account) or account not in names.accounts:
                raise DomainValidationError(f"There's no account called {account}.")
        if body.category is not None:
            _known_category(names, body.category)
        asset = body.asset or main_asset(draft.assets())
        if asset is None:
            raise DomainValidationError("Choose your main asset first, or say which asset it is.")
        if asset not in names.assets:
            raise DomainValidationError(f"There's no asset called {asset}.")
        entry_id = draft.add(
            f"{body.date} * {payee}{f' | {note}' if note else ''}\n"
            f"    {body.account}    {draft.amount(amount, asset)}\n"
            f"    {body.category or body.to_account}"
        )

        def is_as_meant(found: TransactionOut) -> bool:
            first = found.postings[0].amount
            return (
                (found.payee, found.note, found.review) == (payee, note, Review.REVIEWED)
                and [posting.account for posting in found.postings]
                == [body.account, body.category or body.to_account]
                and (first.asset, first.quantity) == (asset, plain(amount))
            )

        added = confirm_reading(draft, names.assets, entry_id, is_as_meant)
    return added[0]


def change_transaction(books: Books, entry_id: str, body: TransactionUpdateIn) -> TransactionOut:
    """Change the category, the mark, or both. All else in the transaction's text stays."""
    given = body.model_fields_set
    if body.category is not None and body.new_category is not None:
        raise DomainValidationError("Choose a category or name a new one, not both.")
    has_category = body.category is not None or body.new_category is not None
    if not has_category and "review" not in given:
        raise DomainValidationError("Say what to change: the category, or the review mark.")

    with books.plainly(), books.write("Change a transaction") as draft:
        text = draft.unchanged(entry_id, body.expected).text
        payee = titled(text)
        names = draft.names()
        meant: list[str] | None = None  # its accounts, if one of them changes
        if has_category:
            accounts = posted_accounts(text)
            old = _only_category(accounts)
            category = (
                _known_category(names, body.category)
                if body.category is not None
                else _new_category(names, body.new_category or "")
            )
            draft.declare_account(category)
            draft.set_account(entry_id, old, category)
            meant = [category if name == old else without_lot(name) for name in accounts]
            draft.message = f"Put {payee} in {_shown(category)}"
        if "review" in given:
            draft.set_mark([entry_id], MARKS[body.review])
        if not has_category:
            draft.message = {
                Review.TO_REVIEW: f"Mark {payee} as to review",
                Review.REVIEWED: f"Mark {payee} as reviewed",
                None: f"Take the review mark off {payee}",
            }[body.review]

        def is_as_meant(found: TransactionOut) -> bool:
            if "review" in given and found.review != body.review:
                return False
            # A posting that takes what's left over is listed once for each asset. And hledger adds
            # one for what a sale gained if none is written, so without a new category they may
            # differ from the text.
            posted = [posting.account for posting in found.postings]
            return meant is None or _in_turn(posted) == _in_turn(meant)

        changed = confirm_reading(draft, names.assets, entry_id, is_as_meant)
    return changed[0]


def replace_entry(
    books: Books, entry_id: str, *, expected: str, text: str, new_categories: Sequence[str]
) -> EntryOut:
    with books.plainly(text, entry_id), books.write("Edit a transaction") as draft:
        before = draft.unchanged(entry_id, expected).text
        draft.message = f"Edit {titled(before)}"
        names = draft.names()
        draft.replace(entry_id, text, expected=expected)
        refuse_lost(draft.entry(entry_id).text, before, names.accounts)
        if new_categories:
            _declare_categories(draft, names, entry_id, new_categories)
        # Read before the save counts, because nothing may fail after that.
        entry = read_entry(draft, entry_id)
    return entry


def _declare_categories(
    draft: Draft, names: Names, entry_id: str, categories: Sequence[str]
) -> None:
    """Add the categories that the new text of a transaction brings along."""
    for category in categories:
        known = _new_category(names, category)
        if known != category:
            raise DomainValidationError(f"There's already a category called {known}.")
        draft.declare_account(category)

    def judge(answers: list[str]) -> None:
        used = {without_lot(row["account"].strip("()[]")) for row in table(answers[0])}
        if unused := [name for name in categories if name not in used]:
            raise DomainValidationError(f"{unused[0]} isn't in the text, so it can't be added.")

    draft.confirm(transaction_commands(names.assets, entry_id)[0], judge=judge)


def review_all(books: Books, *, q: str, version: str, counted: bool) -> None:
    """Mark everything to review that a search finds as reviewed."""
    terms = search_terms(q) or [TO_REVIEW]
    with books.write("Mark as reviewed") as draft:
        # Just as the list looks for them, so that these are the ones it shows.
        if counted:
            found = to_review_among(find_counted(draft, terms).found)
        else:
            found = to_review_in(*draft.outputs(find_command(draft.names().assets, terms)))
        if version_of(found, draft.texts()) != version:
            raise ConflictError(
                "What's to review here has changed since you opened it. Look at it again first."
            )
        ids = {printed.id for printed in found}
        draft.message = f"Mark {len(ids)} transactions as reviewed"
        if len(ids) == 1:
            draft.message = f"Mark {titled(draft.entry(next(iter(ids))).text)} as reviewed"
        draft.set_mark(ids, "*")

        def judge(answers: list[str]) -> None:
            if any(printed.id in ids for printed in to_review_in(answers[0])):
                raise DomainValidationError(_ANOTHER_WAY)

        draft.confirm(find_command([], [TO_REVIEW]), judge=judge)


def confirm_reading(
    draft: Draft,
    assets: Sequence[str],
    entry_id: str,
    is_as_meant: Callable[[TransactionOut], bool],
) -> list[TransactionOut]:
    """Have hledger say how it reads the transaction. The list has it once the draft is saved."""
    found: list[TransactionOut] = []
    text = draft.entry(entry_id).text

    def judge(answers: list[str]) -> None:
        transaction = read_transaction(answers, entry_id, text)
        if not is_as_meant(transaction):
            raise DomainValidationError(_ANOTHER_WAY)
        found.append(transaction)

    draft.confirm(*transaction_commands(assets, entry_id), judge=judge)
    return found


def _only_category(accounts: Sequence[str]) -> str:
    others = [name for name in accounts if not is_owned(name)]
    if not others:
        raise DomainValidationError("Its text has no category to change, only your own accounts.")
    if len(others) > 1:
        raise DomainValidationError(
            "This is split into several parts. Change their categories in its text."
        )
    return others[0]


def _known_category(names: Names, category: str) -> str:
    if category not in categories_among(names.declared_accounts):
        raise DomainValidationError(f"There's no category called {category}.")
    return category


def _new_category(names: Names, category: str) -> str:
    """The new category, or the one that's there already, however its capitals are typed."""
    checked(category, "The category")
    if not _ROOT_RE.match(category):
        raise DomainValidationError("A new category goes under Income or Expenses.")
    known = categories_among(names.declared_accounts)
    if category not in known:
        same = (name for name in known if name.casefold() == category.casefold())
        category = next(same, category)
    return category


def _in_turn(names: Sequence[str]) -> list[str]:
    return [name for i, name in enumerate(names) if i == 0 or names[i - 1] != name]


def _single_spaced(text: str) -> str:
    return re.sub(" +", " ", text)


def _shown(category: str) -> str:
    return category.partition(":")[2].replace(":", ": ")


def titled(text: str) -> str:
    """The payee and the day, as the history names a transaction."""
    header = text.split("\n")[0].partition(";")[0]
    found = re.match(r"([^\s=]+)(?:=\S+)?\s*(?:[*!]\s*)?(?:\([^)]*\)\s*)?([^|]*)", header)
    day, payee = (found[1], found[2].strip()) if found else (header, "")
    return f"{payee} ({day})" if payee else day
