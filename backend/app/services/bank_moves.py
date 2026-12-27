"""Moves that a sync made out of two transactions, and taking them apart again."""

from __future__ import annotations

from decimal import Decimal

from ..books import Books, Draft, posted_accounts
from .accounts import accounts_in
from .bank_books import compose, days_to_write, last_categories, reviewed_command
from .bank_journal import FILE, BankJournal, fingerprint
from .errors import ConflictError
from .overview import is_owned
from .transactions import read_transaction, transaction_commands


def is_recognized_move(books: Books | Draft, entry_id: str, text: str) -> bool:
    """Whether a sync made it, and it's still between two accounts."""
    return _is_between_two(text) and bool(BankJournal(books.read(FILE)).halves_of(entry_id))


def take_apart(books: Books, entry_id: str) -> None:
    """Make two transactions out of a move. A later sync doesn't join them again."""
    with books.write("Take a move apart") as draft:
        text = draft.entry(entry_id).text
        journal = BankJournal(draft.read(FILE))
        halves = journal.halves_of(entry_id)
        if not halves or not _is_between_two(text):
            raise ConflictError("This isn't a move that a sync made out of two transactions.")
        commands = transaction_commands(draft.names().assets, entry_id)
        accounts = accounts_in(draft)
        *answers, reviewed = draft.outputs(*commands, reviewed_command(accounts))
        move = read_transaction(answers, entry_id, text)
        # The accounts may have other names than when it came in.
        account_of = {
            (Decimal(posting.amount.quantity), posting.amount.asset): posting.account
            for posting in move.postings
        }
        if (
            len(move.postings) != 2
            or account_of.keys() != {(half.amount, half.asset) for half in halves}
            or not accounts.keys() >= set(account_of.values())
        ):
            raise ConflictError(
                "This move was changed since the sync made it. Change its text instead."
            )

        categories = last_categories(reviewed, accounts)
        account_ids = [account_of[half.amount, half.asset] for half in halves]
        days = days_to_write(draft, [[pair] for pair in zip(halves, account_ids, strict=True)])
        is_replaced = False
        for half, account_id, day in zip(halves, account_ids, days, strict=True):
            account = accounts[account_id]
            if not account.is_everyday:
                # Only what it holds is recorded, not what happens in it.
                journal.became(half, None, None, apart=True)
                continue
            single = compose(half, account.id, day, draft, categories)
            if is_replaced:
                single_id = draft.add(single)
            else:
                draft.replace(entry_id, single, expected=text)
                single_id, is_replaced = entry_id, True
            journal.became(half, single_id, fingerprint(single, account.id), apart=True)
        if not is_replaced:
            raise ConflictError("Neither of its accounts is an everyday one any more.")
        draft.put(FILE, journal.text())
        draft.message = f"Take apart {move.payee} ({move.date})"


def _is_between_two(text: str) -> bool:
    accounts = posted_accounts(text)
    return len(accounts) == 2 and accounts[0] != accounts[1] and all(map(is_owned, accounts))
