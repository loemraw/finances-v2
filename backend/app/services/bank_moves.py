"""Moves made out of two transactions at the banks, and taking them apart again."""

from __future__ import annotations

from decimal import Decimal

from ..books import Books, Draft, parts_of, posted_accounts, with_comments
from .accounts import accounts_in
from .bank_books import compose, days_to_write, last_categories, reviewed_command
from .bank_journal import FILE, BankJournal, fingerprint
from .errors import ConflictError
from .overview import is_owned
from .transactions import read_transaction, transaction_commands


def is_recognized_move(books: Books | Draft, entry_id: str, text: str) -> bool:
    """Whether it was two transactions at the banks, and it's still between two accounts."""
    return _is_between_two(text) and bool(BankJournal(books.read(FILE)).halves_of(entry_id))


def take_apart(books: Books, entry_id: str) -> None:
    """Make two transactions out of a move. A later sync doesn't join them again."""
    with books.write("Take a move apart") as draft:
        text = draft.entry(entry_id).text
        journal = BankJournal(draft.read(FILE))
        halves = journal.halves_of(entry_id)
        if not halves or not _is_between_two(text):
            raise ConflictError("This isn't a move that was two transactions at the banks.")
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
            raise ConflictError("This move was changed since it was made. Change its text instead.")

        categories = last_categories(reviewed, accounts)
        account_ids = [account_of[half.amount, half.asset] for half in halves]
        days = days_to_write(draft, [[pair] for pair in zip(halves, account_ids, strict=True)])
        # What someone wrote at an account stays there. All else goes with the first one written.
        written = parts_of(text)
        own = {part.account: part.comments for part in written.postings}
        general = [
            *filter(None, [written.code, move.note]),
            *written.comments,
            *(
                comment
                for name, comments in own.items()
                if name not in accounts or not accounts[name].is_everyday
                for comment in comments
            ),
        ]
        others = [sent for sent in journal.of_entry(entry_id) if sent not in halves]
        is_replaced = False
        for half, account_id, day in zip(halves, account_ids, days, strict=True):
            single_id = single_written = None
            if accounts[account_id].is_everyday:
                single = compose(half, account_id, day, draft, categories)
                single = with_comments(single, [general, own.get(account_id, ()), []])
                general = []
                if is_replaced:
                    single_id = draft.add(single)
                else:
                    draft.replace(entry_id, single, expected=text)
                    single_id, is_replaced = entry_id, True
                single_written = fingerprint(single, account_id)
            # Otherwise only what the account holds is recorded, not what happens in it.
            journal.became(half, single_id, single_written, apart=True)
            for sent in others:  # from before the account was connected again
                if sent.amount == half.amount:
                    journal.became(sent, single_id, None, apart=True)
        if not is_replaced:
            raise ConflictError("Neither of its accounts is an everyday one any more.")
        draft.put(FILE, journal.text())
        draft.message = f"Take apart {move.payee} ({move.date})"


def _is_between_two(text: str) -> bool:
    accounts = posted_accounts(text)
    return len(accounts) == 2 and accounts[0] != accounts[1] and all(map(is_owned, accounts))
