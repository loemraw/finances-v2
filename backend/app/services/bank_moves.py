"""Moves made out of two transactions at the banks, and taking them apart again."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

from ..books import Books, Draft, new_id, parts_of, posted_accounts, with_comments, with_own_id
from ..money import plain
from .accounts import accounts_in
from .bank_books import compose, days_to_write, last_categories, reviewed_command
from .bank_journal import FILE, BankJournal, fingerprint
from .errors import ConflictError
from .overview import UNEXPLAINED, is_owned, quantities_command, read_quantities
from .places import Updates, balances_commands, choose_place, keep_balances
from .transactions import read_transaction, transaction_commands

_WOULD_CHANGE = "Taking this apart would change"


def is_recognized_move(books: Books | Draft, entry_id: str, text: str) -> bool:
    """Whether it was two transactions at the banks, and it's still between two accounts."""
    return _is_between_two(text) and bool(BankJournal(books.read(FILE)).halves_of(entry_id))


def take_apart(books: Books, entry_id: str) -> None:
    """Make two transactions out of a move. A later sync doesn't join them again."""
    with books.plainly(), books.write("Take a move apart") as draft:
        text = draft.entry(entry_id).text
        journal = BankJournal(draft.read(FILE))
        halves = journal.halves_of(entry_id)
        if not halves or not _is_between_two(text):
            raise ConflictError("This isn't a move that was two transactions at the banks.")
        accounts = accounts_in(draft)
        assets = draft.names().assets
        *answers, reviewed, has, has_later = draft.outputs(
            *transaction_commands(assets, entry_id),
            reviewed_command(accounts),
            *balances_commands(assets),
        )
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
        moved_on = date.fromisoformat(move.date)
        updates = Updates(draft, account_ids, min(moved_on, *days))
        [then] = draft.outputs(quantities_command(assets, moved_on))
        on_their_days = set()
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
                around = updates.around(entry_id, account_id, half.asset)
                # On another day than the move, it may be on the other side of an update.
                on_day = [
                    one if one.update.day == day else replace(one, is_after=one.update.day < day)
                    for one in around
                ]
                if on_day != around or (day <= date.today()) != (moved_on <= date.today()):
                    # It counts on its real day then, because this has to work in any case. An
                    # account above it with such an update has what's left of that.
                    on_their_days |= {account_id, *(one.update.account for one in around)}
                _, place = choose_place([day], [on_day], accounts, refuse=_WOULD_CHANGE)
                if is_replaced:
                    single_id = draft.add(with_own_id(single, new_id()), **place.ids)
                else:
                    draft.replace(entry_id, with_own_id(single, entry_id), expected=text)
                    if not place.has(updates.number_of(entry_id)):
                        draft.move(entry_id, **place.ids)
                    single_id, is_replaced = entry_id, True
                single_written = fingerprint(single, account_id)
            else:
                # What happens in it isn't recorded, only what it holds, if nothing later says that.
                # An update in the future doesn't yet.
                by_now = max(moved_on, date.today())
                later = [
                    one.update
                    for one in updates.around(entry_id, account_id, half.asset)
                    if not one.is_after and one.update.day <= by_now
                ]
                following = min(later, key=lambda update: update.order, default=None)
                if following and following.account != account_id and following.day == moved_on:
                    # That one counts what's in this account by then, so it has to stay the same.
                    amount = draft.amount(half.amount, half.asset)
                    _record_holding(draft, moved_on, account_id, amount, before=following.id)
                elif following is None or following.account != account_id:
                    held = read_quantities(then).get(account_id, {}).get(half.asset, Decimal(0))
                    amount = draft.amount(Decimal(plain(held)), half.asset)
                    _record_holding(draft, moved_on, account_id, f"= {amount}")
            journal.became(half, single_id, single_written, apart=True)
            for sent in others:  # from before the account was connected again
                if sent.amount == half.amount:
                    journal.became(sent, single_id, None, apart=True)
        if not is_replaced:
            raise ConflictError("Neither of its accounts is an everyday one any more.")
        keep_balances(
            draft,
            [has, has_later],
            assets,
            accounts,
            refuse=_WOULD_CHANGE,
            besides=on_their_days,
        )
        draft.put(FILE, journal.text())
        draft.message = f"Take apart {move.payee} ({move.date})"


def _record_holding(
    draft: Draft, day: date, account_id: str, amount: str, *, before: str | None = None
) -> None:
    draft.declare_account(UNEXPLAINED)
    draft.add(f"{day} Update\n    {account_id}    {amount}\n    {UNEXPLAINED}", before=before)


def _is_between_two(text: str) -> bool:
    accounts = posted_accounts(text)
    return len(accounts) == 2 and accounts[0] != accounts[1] and all(map(is_owned, accounts))
