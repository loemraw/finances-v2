"""What happened in one account, and single transactions."""

from __future__ import annotations

from datetime import date, timedelta

from ..books import Books, amount_of, exact_name, exactly, table
from ..money import plain
from ..schemas import EntryOut, RegisterEntryOut, RegisterOut
from .errors import NotFoundError
from .overview import OWNED, UNEXPLAINED


def read_register(
    books: Books, account_id: str, asset: str, *, before: str | None, limit: int
) -> RegisterOut:
    """The transactions of one asset in an account up to today, newest first."""
    if account_id not in books.lines("accounts", OWNED):
        raise NotFoundError("There's no such account.")
    # With the asset as the last part of its account, a register shows only that asset. Not even
    # a query by asset does: it also finds what was bought with it.
    holding = f"{account_id}:{asset}"
    only = [exact_name(holding), f"not:acct:{exact_name(holding).removesuffix('$')}:"]
    until = ["-e", str(date.today() + timedelta(days=1))]
    lines, ids = books.outputs(
        ["aregister", *only, "-E", "--pivot", "acct:cur", "-O", "csv", *until, *exactly([asset])],
        ["register", exact_name(account_id), "-E", "--pivot", "id", "-O", "csv", *until],
    )
    id_of = {row["txnidx"]: row["account"].strip("()[]") for row in table(ids)}
    rows = [
        RegisterEntryOut(
            id=id_of.get(row["txnidx"], ""),
            date=row["date"],
            description=row["description"],
            change=plain(amount_of(row["amount"])),
            balance=plain(amount_of(row["balance"])),
            is_update=row["otheraccounts"].rpartition(":")[0] == UNEXPLAINED,
        )
        for row in reversed(table(lines))
    ]
    start = 0
    if before is not None:
        start = next((i for i, row in enumerate(rows, 1) if row.id == before), 0)
        if not start:
            raise NotFoundError("The entry this list went on from is gone. Load it again.")
    entries = rows[start : start + limit]
    return RegisterOut(entries=entries, next=entries[-1].id if len(rows) > start + limit else None)


def read_entry(books: Books, entry_id: str) -> EntryOut:
    entry = books.entry(entry_id)
    return EntryOut(id=entry.id, text=entry.text, file=entry.file, line=entry.line)


def delete_entry(books: Books, entry_id: str, *, expected: str) -> None:
    with books.write("Delete a transaction") as draft:
        header = draft.entry(entry_id).text.split("\n")[0]
        draft.message = f"Delete {header.partition(';')[0].strip()}"
        draft.delete(entry_id, expected=expected)
