"""What came into the books after a day that was about that day or an earlier one.

It compares the books as they are with those at the end of that day, which the history has. So it
explains why a figure that someone remembers isn't there any more.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Set
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext

from ..books import EXACT_PLACES, Books, PastBooks, any_name
from ..money import plain
from ..schemas import LaterOut, TransactionOut
from .changes import Holdings, NetWorth, net_worth_accounts, read_worth
from .errors import DomainValidationError
from .overview import by_name, needed_main_asset
from .prices import value_of
from .transactions import list_found

# Enough to multiply and add up the largest amounts without rounding.
_DIGITS = 100
# With more, listing all of them is quicker than looking for each.
_MOST_TO_FIND = 200
# An amount that says what's there afterwards. What it changes depends on everything before it.
_SETS_BALANCE_RE = re.compile(r"^\s+\S.*?(?:  |\t)\s*=", re.MULTILINE)

type _Changed = dict[str, Decimal]  # what a transaction changes in own accounts, by asset


def read_later(books: Books, day: date) -> LaterOut | None:
    """None if the net worth of that day is still what it was, or if there's no telling."""
    order = by_name(assets := books.assets(), main := needed_main_asset(assets))
    if day >= date.today():
        return None
    midnight = datetime.combine(day + timedelta(days=1), time.min).astimezone()
    try:
        with books.before(midnight) as past, localcontext(prec=_DIGITS):
            if past is None:
                return None
            own_then = net_worth_accounts(past, day)
            then = read_worth(past, own_then.pattern, day, main, order)
            own_now = net_worth_accounts(books, date.today())
            now = read_worth(books, own_now.pattern, day, main, order)
            if then.total.value is None or now.total.value is None or then.amount == now.amount:
                return None
            found = _Compared(books, past, day)
            listed = found.different(own_now, own_then)
            return _answer(then, now, main, listed)
    except DomainValidationError:
        # hledger can't read them as they were. Something from outside may have changed since.
        return None


def _answer(
    then: Holdings, now: Holdings, main: str, listed: list[tuple[TransactionOut, _Changed]]
) -> LaterOut:
    effect = Decimal(0)
    transactions = []
    for transaction, changed in listed:
        values = (value_of(asset, n, main, now.prices) for asset, n in changed.items())
        part = sum((value for value in values if value is not None), Decimal(0))
        # A purchase at the day's price did nothing to the total, like a move between accounts.
        if abs(part) > len(changed) * Decimal(1).scaleb(-EXACT_PLACES):
            transaction.counted = plain(part)
            transactions.append(transaction)
            effect += part
    others = now.amount - then.amount - effect
    rounded = len(then.values) + len(now.values) + sum(len(changed) for _, changed in listed)
    if abs(others) <= rounded * Decimal(1).scaleb(-EXACT_PLACES):
        effect, others = effect + others, Decimal(0)
    return LaterOut(
        said=plain(then.amount),
        says=plain(now.amount),
        transactions=transactions,
        effect=plain(effect),
        others=plain(others),
    )


class _Compared:
    """The transactions up to a day that aren't the same in the books of then and now."""

    def __init__(self, books: Books, past: PastBooks, day: date) -> None:
        texts, texts_then = books.texts(), past.texts()
        ids = {id for id in texts.keys() | texts_then.keys() if texts.get(id) != texts_then.get(id)}
        ids |= {
            id
            for known in (texts, texts_then)
            for id, text in known.items()
            if _SETS_BALANCE_RE.search(text)
        }
        terms = [f"date:..{day + timedelta(days=1)}"]
        if len(ids) <= _MOST_TO_FIND:
            terms.append(f"tag:^id$={any_name(sorted(ids))}")
        self.now = _by_id(books, terms, texts, ids)
        self.then = _by_id(past, terms, texts_then, ids)

    def different(self, now: NetWorth, then: NetWorth) -> list[tuple[TransactionOut, _Changed]]:
        """Those that changed something else, the newest first, each with how much more it is."""
        found = []
        for id in self.now.keys() | self.then.keys():
            changed: defaultdict[str, Decimal] = defaultdict(Decimal)
            for known, accounts, sign in ((self.now, now, 1), (self.then, then, -1)):
                if id in known:
                    for asset, quantity in _own(known[id], accounts.accounts).items():
                        changed[asset] += sign * quantity
            if any(changed.values()):
                # As it was, if it's gone or about a later day now.
                found.append((self.now.get(id) or self.then[id], dict(changed)))
        return sorted(found, key=lambda one: (one[0].date, one[0].id), reverse=True)


def _by_id(
    books: Books | PastBooks, terms: list[str], texts: Mapping[str, str], ids: Set[str]
) -> dict[str, TransactionOut]:
    if not ids:
        return {}
    return {one.id: one for one in list_found(books, terms, texts) if one.id in ids}


def _own(transaction: TransactionOut, accounts: Set[str]) -> _Changed:
    changed: defaultdict[str, Decimal] = defaultdict(Decimal)
    for posting in transaction.postings:
        if posting.account in accounts:
            changed[posting.amount.asset] += Decimal(posting.amount.quantity)
    return changed
