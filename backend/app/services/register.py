"""What happened in one account, and single transactions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..books import Books, amount_of, exact_name, exactly, table
from ..money import plain
from ..schemas import EntryOut, RegisterEntryOut, RegisterOut
from .bank_moves import is_recognized_move
from .errors import NotFoundError
from .overview import OWNED, UNEXPLAINED
from .unmoved import Unmoved, read_unmoved, unmoved_command


def read_register(
    books: Books, account_id: str, asset: str, *, before: str | None, limit: int
) -> RegisterOut:
    """The transactions of one asset in an account up to today, newest first."""
    # With the asset as the last part of its account, a register shows only that asset. Not even
    # a query by asset does: it also finds what was bought with it.
    holding = f"{account_id}:{asset}"
    by_asset = ["--pivot", "acct:cur"]
    until = ["-e", str(date.today() + timedelta(days=1))]
    known, found, ids, unmoved = books.outputs(
        ["accounts", OWNED],
        ["accounts", "--used", *by_asset, f"{exact_name(account_id).removesuffix('$')}:"],
        ["register", exact_name(account_id), "-E", "--pivot", "id", "-O", "csv", *until],
        unmoved_command(exact_name(account_id), *until),
    )
    if account_id not in known.splitlines():
        raise NotFoundError("There's no such account.")
    lines = ""
    if holding in found.splitlines():  # asked about anything else, `aregister` fails
        only = [exact_name(holding), f"not:acct:{exact_name(holding).removesuffix('$')}:"]
        as_table = ["-O", "csv", *exactly([asset])]
        [lines] = books.outputs(["aregister", *only, "-E", *by_asset, *as_table, *until])
    id_of = {row["txnidx"]: row["account"].strip("()[]") for row in table(ids)}
    rows = [
        _Row(
            day=row["date"],
            transaction=int(row["txnidx"]),
            description=row["description"],
            change=amount_of(row["amount"]),
            balance=amount_of(row["balance"]),
            is_update=row["otheraccounts"].rpartition(":")[0] == UNEXPLAINED,
        )
        for row in table(lines)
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


def _add_unmoved(rows: list[_Row], update: Unmoved) -> None:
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
    entry = books.entry(entry_id)
    return EntryOut(
        id=entry.id,
        text=entry.text,
        file=entry.file,
        line=entry.line,
        recognized_move=is_recognized_move(books, entry.id, entry.text),
    )


def delete_entry(books: Books, entry_id: str, *, expected: str) -> None:
    with books.write("Delete a transaction") as draft:
        header = draft.entry(entry_id).text.split("\n")[0]
        draft.message = f"Delete {header.partition(';')[0].strip()}"
        draft.delete(entry_id, expected=expected)
