"""What happened in one account, and single transactions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..books import (
    Books,
    Draft,
    amounts_of,
    exact_account,
    exact_name,
    exactly,
    parse_report,
    table,
    without_lot,
)
from ..money import plain
from ..schemas import EntryOut, RegisterEntryOut, RegisterOut
from .bank_moves import is_recognized_move
from .errors import NotFoundError
from .overview import NO_ACCOUNT, UNEXPLAINED, identities, is_owned
from .unmoved import Update, read_unmoved, unmoved_command


def read_register(
    books: Books, account_id: str, asset: str, *, before: str | None, limit: int
) -> RegisterOut:
    """The transactions of one asset in an account up to today, newest first."""
    return books.at_once(lambda: _read(books, account_id, asset, before=before, limit=limit))


def _read(
    books: Books, account_id: str, asset: str, *, before: str | None, limit: int
) -> RegisterOut:
    names = books.names()
    if account_id not in identities(filter(is_owned, names.accounts), {}):
        raise NotFoundError(NO_ACCOUNT)
    # Not even a query by asset shows only that asset: it also finds what was bought with it.
    account = exact_account(account_id)
    until = ["-e", str(date.today() + timedelta(days=1))]
    exact = ["-E", "-O", "csv", *exactly(names.assets)]
    # Its lots are the only accounts under it that belong to it.
    under = f"not:acct:{exact_name(account_id).removesuffix('$')}:[^{{]"
    lines, postings, unmoved = books.outputs(
        ["aregister", exact_name(account_id), under, *exact, *until],
        ["register", account, "--pivot", "id", *exact, *until],
        unmoved_command(account, *until),
    )
    id_of = {}
    moved = set()
    # After the last posting of each transaction. The balance that `aregister` gives also counts
    # transactions that only touch an account below this one.
    balance_of = {}
    for row in table(postings):
        id_of[row["txnidx"]] = row["account"].strip("()[]")
        balance_of[row["txnidx"]] = amounts_of(row["total"]).get(asset, Decimal(0))
        if asset in amounts_of(row["amount"]):
            moved.add(row["txnidx"])
    rows = [
        _Row(
            day=row["date"],
            transaction=int(row["txnidx"]),
            description=row["description"],
            change=amounts_of(row["amount"]).get(asset, Decimal(0)),
            balance=balance_of[row["txnidx"]],
            is_update=row["otheraccounts"] == UNEXPLAINED,
        )
        for row in table(lines)
        if row["txnidx"] in moved
    ]
    for update in read_unmoved(unmoved):
        if update.account == account_id and update.asset == asset:
            _add_unmoved(rows, update)
    entries = [
        RegisterEntryOut(
            id=id_of.get(str(row.transaction), ""),
            date=row.day,
            description=row.description,
            change=plain(row.change),
            balance=plain(row.balance),
            is_update=row.is_update,
        )
        for row in reversed(rows)
    ]
    start = 0
    if before is not None:
        start = next((i for i, row in enumerate(entries, 1) if row.id == before), 0)
        if not start:
            raise NotFoundError("The entry this list went on from is gone. Load it again.")
    shown = entries[start : start + limit]
    return RegisterOut(entries=shown, next=shown[-1].id if len(entries) > start + limit else None)


@dataclass(frozen=True)
class _Row:
    day: str
    transaction: int  # its number in the books
    description: str
    change: Decimal
    balance: Decimal
    is_update: bool


def _add_unmoved(rows: list[_Row], update: Update) -> None:
    """Put an update that changed nothing where it belongs, oldest first."""
    if any(row.transaction == update.transaction for row in rows):
        return
    before = [
        i
        for i, row in enumerate(rows)
        if (row.day, row.transaction) < (update.day, update.transaction)
    ]
    place = before[-1] + 1 if before else 0
    rows.insert(
        place,
        _Row(
            day=update.day,
            transaction=update.transaction,
            description=update.description,
            change=Decimal(0),
            balance=rows[place - 1].balance if place else Decimal(0),
            is_update=update.other_accounts == {UNEXPLAINED},
        ),
    )


def read_entry(books: Books, entry_id: str) -> EntryOut:
    return books.at_once(lambda: entry_in(books, entry_id))


def entry_in(books: Books | Draft, entry_id: str) -> EntryOut:
    entry = books.entry(entry_id)
    return EntryOut(
        id=entry.id,
        text=entry.text,
        file=entry.file,
        line=entry.line,
        recognized_move=is_recognized_move(books, entry.id, entry.text),
    )


def delete_entry(books: Books, entry_id: str, *, expected: str) -> None:
    with books.plainly(), books.write("Delete a transaction") as draft:
        draft.entry(entry_id)  # raises if it's gone
        accounts = identities(draft.names().accounts, draft.accounts())

        def describe(answers: list[str]) -> None:
            for entry in parse_report(answers[0]):
                named = {without_lot(posting["paccount"]): None for posting in entry["tpostings"]}
                owned = [accounts[name].title for name in named if is_owned(name)]
                what = entry["tdescription"] or "the entry"
                where = f" from {' and '.join(owned)}" if owned else ""
                draft.message = f"Delete {what} of {entry['tdate']}{where}"

        query = f"tag:^id$={exact_name(entry_id)}"
        draft.confirm(["print", query, "-O", "json"], judge=describe)
        draft.delete(entry_id, expected=expected)
