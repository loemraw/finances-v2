"""What was added, changed or deleted after a day that was about that day or an earlier one.

It compares the books as they are with those at the end of that day, which the history has. So it
explains why a figure that someone remembers isn't there any more.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from ..books import EXACT_PLACES, Books, PastBooks, amounts_of, any_name, exactly, table
from ..money import plain
from ..schemas import LaterOut, LaterTransactionOut, TransactionOut
from .changes import Holdings, net_worth_accounts, read_worth
from .errors import DomainValidationError
from .overview import by_name, needed_main_asset
from .prices import value_of
from .transactions import list_commands, read_list

# Enough to multiply and add up the largest amounts without rounding.
_DIGITS = 100
# With more, listing all of them is quicker than looking for each.
_MOST_TO_FIND = 200
# An amount that says what's there afterwards. What it changes depends on everything before it.
_SETS_BALANCE_RE = re.compile(r"^\s+\S.*?(?:  |\t)\s*=", re.MULTILINE)

type _Since = Literal["added", "changed", "deleted"]
type _Changed = Mapping[str, Decimal]  # what a transaction changes in own accounts, by asset


@dataclass(frozen=True)
class _Different:
    transaction: TransactionOut
    since: _Since
    changed: _Changed  # how much more it is now


def read_later(books: Books, day: date) -> LaterOut | None:
    """None if the net worth of that day is still what it was, or if there's no telling."""
    return books.at_once(lambda: _read(books, day))


def _read(books: Books, day: date) -> LaterOut | None:
    order = by_name(assets := books.assets(), main := needed_main_asset(assets))
    if day >= date.today():
        return None
    midnight = datetime.combine(day + timedelta(days=1), time.min).astimezone()
    try:
        with books.before(midnight) as past, localcontext(prec=_DIGITS):
            # Without ids there's no telling which transactions were there already.
            if past is None or not past.has_ids():
                return None
            own_then = net_worth_accounts(past, day)
            then = read_worth(past, own_then, day, main, order)
            own_now = net_worth_accounts(books, date.today())
            now = read_worth(books, own_now, day, main, order)
            if then.total.value is None or now.total.value is None or then.amount == now.amount:
                return None
            return _answer(then, now, main, _different(books, past, own_now, own_then, day))
    except DomainValidationError:
        # hledger can't read them as they were. Something from outside may have changed since.
        return None


def _answer(then: Holdings, now: Holdings, main: str, different: list[_Different]) -> LaterOut:
    effect = Decimal(0)
    transactions = []
    for one in different:
        values = (value_of(asset, n, main, now.prices) for asset, n in one.changed.items())
        part = sum((value for value in values if value is not None), Decimal(0))
        # A purchase at the day's price did nothing to the total, like a move between accounts.
        if abs(part) > len(one.changed) * Decimal(1).scaleb(-EXACT_PLACES):
            said = {**dict(one.transaction), "counted": plain(part), "since": one.since}
            transactions.append(LaterTransactionOut.model_validate(said))
            effect += part
    others = now.amount - then.amount - effect
    rounded = len(then.values) + len(now.values) + sum(len(one.changed) for one in different)
    if abs(others) <= rounded * Decimal(1).scaleb(-EXACT_PLACES):
        effect, others = effect + others, Decimal(0)
    return LaterOut(
        said=plain(then.amount),
        says=plain(now.amount),
        transactions=transactions,
        effect=plain(effect),
        others=plain(others),
    )


def _different(
    books: Books, past: PastBooks, own_now: str, own_then: str, day: date
) -> list[_Different]:
    """The transactions that changed something else up to a day in the books of then."""
    texts, texts_then = books.texts(), past.texts()
    ids = {id for id in texts.keys() | texts_then.keys() if texts.get(id) != texts_then.get(id)}
    ids |= {
        id
        for known in (texts, texts_then)
        for id, text in known.items()
        if _SETS_BALANCE_RE.search(text)
    }
    if not ids:
        return []
    now = _what_they_did(books, own_now, day, texts, ids)
    then = _what_they_did(past, own_then, day, texts_then, ids)
    found = []
    for id in now.keys() | then.keys():
        changed: defaultdict[str, Decimal] = defaultdict(Decimal)
        for known, sign in ((now, 1), (then, -1)):
            if id in known:
                for asset, quantity in known[id][1].items():
                    changed[asset] += sign * quantity
        if any(changed.values()):
            # As it was, if it's gone or about a later day now.
            transaction, _ = now.get(id) or then[id]
            since: _Since = "changed"
            if id not in texts_then:
                since = "added"
            elif id not in texts:
                since = "deleted"
            found.append(_Different(transaction, since, dict(changed)))
    return sorted(found, key=lambda one: (one.transaction.date, one.transaction.id), reverse=True)


def _what_they_did(
    books: Books | PastBooks, own: str, day: date, texts: Mapping[str, str], ids: Set[str]
) -> dict[str, tuple[TransactionOut, _Changed]]:
    """The transactions that changed own accounts up to a day, and by what, by their id."""
    narrowed = [f"tag:^id$={any_name(sorted(ids))}"] if len(ids) <= _MOST_TO_FIND else []
    # By the day of each part, which may have one of its own.
    days = ["-e", str(day + timedelta(days=1))]
    symbols = books.names().assets
    moves, *listed = books.outputs(
        ["register", "-O", "csv", *exactly(symbols), *days, f"acct:{own}", *narrowed],
        *list_commands(symbols, narrowed),
    )
    changed: defaultdict[int, defaultdict[str, Decimal]]
    changed = defaultdict(lambda: defaultdict(Decimal))
    for row in table(moves):
        for asset, quantity in amounts_of(row["amount"]).items():
            changed[int(row["txnidx"])][asset] += quantity
    return {
        one.id: (one, changed[place])
        for place, one in read_list(listed, texts).items()
        if one.id in ids and place in changed
    }
