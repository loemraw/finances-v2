"""bank.journal: what the banks sent, so that nothing is ever brought in twice.

Each line is a comment with JSON in it. One with an `id` is a transaction at the bank. One without
says how far an account is: from which day on it takes transactions (`since`), up to which day it
has everything (`synced`), which accounts at the bank it was before (`before`), and the day of the
latest transaction it had already, so that someone may have entered what posts later (`continues`).
It also has the moment it was saved (`saved`). Every sync that finds something writes the lines
of all its accounts, and of what these were before, so an older one can only be undone after the
newer ones.

`account` is what the `synced:` tag of an account in the books says. As all of this is in the
books, undoing a sync also undoes what the app knows about it.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .bank_answers import BankTransaction
from .errors import ConflictError

FILE = "bank.journal"
# How long it may take, if the bank doesn't say when something happened.
MOST_DAYS_TO_POST = timedelta(days=5)
# How long after the latest transaction a transfer may still turn up that's there already.
FIRST_DAYS = timedelta(days=3)
_COMMENT = "; "

type _Line = dict[str, Any]


@dataclass(frozen=True)
class Progress:
    since: date
    synced: date | None = None
    before: tuple[str, ...] = ()
    continues: date | None = None

    def had(self, day: date) -> bool:
        """Whether there were transactions already on this day, or later."""
        return self.continues is not None and day <= self.continues

    def may_have(self, sent: BankTransaction) -> bool:
        """Whether it may be in the books from the day it happened, though the bank is new."""
        if self.continues is None:
            return False
        if sent.is_day_known:
            return sent.day <= self.continues + FIRST_DAYS
        return sent.posted <= self.continues + MOST_DAYS_TO_POST


@dataclass(frozen=True)
class Sent:
    """A transaction that a bank sent."""

    number: int  # of its line
    account: str
    id: str
    day: date
    posted: date
    amount: Decimal
    asset: str
    payee: str
    description: str
    entry: str | None  # the transaction in the books that it became
    # Tells whether someone has changed that one since. None if a sync didn't write it.
    written: str | None
    is_apart: bool  # someone said that it isn't half of a move

    @property
    def facts(self) -> tuple[str, Decimal, date]:
        """What it has in common with itself under another id, or from another service."""
        return self.asset, self.amount, self.posted

    @property
    def is_day_known(self) -> bool:
        """Whether it says when it happened. Some services only give the day it was posted."""
        return self.day != self.posted

    def may_be(self, other: Sent) -> bool:
        """Whether both can be the same transaction."""
        is_same_day = self.day == other.day or not (self.is_day_known and other.is_day_known)
        return self.facts == other.facts and is_same_day


class BankJournal:
    def __init__(self, text: str) -> None:
        self._texts = text.removesuffix("\n").split("\n") if text else []
        self._lines = [_read(line) for line in self._texts]
        self._progress = {
            line["account"]: number
            for number, line in enumerate(self._lines)
            if line and "id" not in line
        }
        self._known: defaultdict[str, set[str]] = defaultdict(set)
        for line in self._lines:
            if line and "id" in line:
                self._known[line["account"]].add(line["id"])

    def text(self) -> str:
        return "".join(f"{text}\n" for text in self._texts)

    def progress(self, account: str) -> Progress | None:
        number = self._progress.get(account)
        line = None if number is None else self._lines[number]
        if line is None:
            return None
        synced, continues = line.get("synced"), line.get("continues")
        try:
            since = date.fromisoformat(line["since"])
            if continues is True:  # before Plaid came, it always started on the day after
                continues = str(since - timedelta(days=1))
            return Progress(
                since=since,
                # It was a moment then.
                synced=datetime.fromisoformat(synced).astimezone().date() if synced else None,
                before=tuple(line.get("before", ())),
                continues=date.fromisoformat(continues) if continues else None,
            )
        except (KeyError, TypeError, ValueError):
            return None  # someone has changed the line by hand

    def set_progress(
        self,
        account: str,
        *,
        since: date,
        synced: date | None,
        before: Iterable[str],
        continues: date | None,
    ) -> None:
        line: _Line = {
            "account": account,
            "since": str(since),
            "synced": str(synced) if synced else None,
            "saved": datetime.now(UTC).isoformat(),
        }
        if before := list(before):
            line["before"] = before
        if continues:
            line["continues"] = str(continues)
        self._put(self._progress.setdefault(account, len(self._lines)), line)
        for name in before:
            if (number := self._progress.get(name)) is not None:
                self._put(number, {**(self._lines[number] or {}), "saved": line["saved"]})

    def names_of(self, account: str) -> tuple[str, ...]:
        """What an account in the books is and was at the bank."""
        progress = self.progress(account)
        return (account, *(progress.before if progress else ()))

    def has(self, account: str, transaction_id: str) -> bool:
        return any(transaction_id in self._known[name] for name in self.names_of(account))

    def add(self, account: str, sent: BankTransaction, asset: str) -> Sent:
        line: _Line = {
            "account": account,
            "id": sent.id,
            "date": str(sent.day),
            "posted": str(sent.posted),
            "amount": f"{sent.amount:f}",
            "asset": asset,
            "payee": sent.payee,
            "description": sent.description,
            "memo": sent.memo,
            "entry": None,
        }
        number = len(self._lines)
        self._put(number, line)
        self._known[account].add(sent.id)
        found = _sent(number, line)
        assert found is not None  # it was just written
        return found

    def replace(self, number: int, sent: BankTransaction) -> None:
        """The bank has put this one in the place of the one in that line."""
        line = dict(self._lines[number] or {})
        self._known[line["account"]].add(sent.id)
        now = {"id": sent.id, "date": str(sent.day), "posted": str(sent.posted)}
        self._put(number, line | now)

    def became(
        self, sent: Sent, entry: str | None, written: str | None, *, apart: bool = False
    ) -> None:
        """Remember which transaction in the books it is, and the `fingerprint` of that."""
        line = dict(self._lines[sent.number] or {})
        line |= {"entry": entry, "written": written}
        line.pop("apart", None)
        if apart:
            line["apart"] = True
        self._put(sent.number, line)

    def transactions(self) -> Iterator[Sent]:
        for number, line in enumerate(self._lines):
            if line and "id" in line and (sent := _sent(number, line)):
                yield sent

    def of_entry(self, entry_id: str) -> list[Sent]:
        """What became this transaction in the books."""
        return [
            sent
            for number, line in enumerate(self._lines)
            if line and line.get("entry") == entry_id and (sent := _sent(number, line))
        ]

    def halves_of(self, entry_id: str) -> list[Sent]:
        """The two transactions that were made one move. Nothing if it isn't such a move."""
        found = [sent for sent in self.of_entry(entry_id) if sent.written]
        return found if len(found) == 2 else []

    def _put(self, number: int, line: _Line) -> None:
        text = json.dumps(line, ensure_ascii=False)
        if number == len(self._lines):
            self._lines.append(line)
            self._texts.append(_COMMENT + text)
        else:
            self._lines[number] = line
            self._texts[number] = _COMMENT + text


def refuse_twice(was: str, becomes: str) -> None:
    """Raise if something from a bank would be in the books twice, and isn't already."""
    if _repeated(becomes) - _repeated(was):
        raise ConflictError(
            "A later sync has brought in the same again, so this would have it in the books twice."
        )


def _repeated(text: str) -> Counter[tuple[object, ...]]:
    """What's there more than once in an account, under all the names it had at its banks."""
    lines = list(filter(None, map(_read, text.split("\n"))))
    names_of: dict[str, frozenset[str]] = {}
    for line in lines:
        names = frozenset({line["account"], *line.get("before", ())})
        names = names.union(*(names_of.get(name, ()) for name in names))
        names_of |= dict.fromkeys(names, names)

    ids: Counter[tuple[object, ...]] = Counter()
    # After connecting again, the same one may have another id.
    alike: defaultdict[tuple[object, ...], list[Sent]] = defaultdict(list)
    for number, line in enumerate(lines):
        if "id" not in line or (sent := _sent(number, line)) is None:
            continue
        names = names_of.get(sent.account, frozenset({sent.account}))
        ids[names, sent.id] += 1
        if sent.entry:
            alike[names, sent.facts].append(sent)
    more: Counter[tuple[object, ...]] = Counter()
    for what, same in alike.items():
        days = {sent.day for sent in same} if all(sent.is_day_known for sent in same) else {None}
        for day in days:
            of_day = [sent for sent in same if day in (None, sent.day)]
            # The bank itself may have sent several that are alike.
            from_one = max(Counter(sent.account for sent in of_day).values())
            more[what] += max(len({sent.entry for sent in of_day}) - from_one, 0)
    return ids - Counter(dict.fromkeys(ids, 1)) + more


def fingerprint(text: str, account_id: str) -> str:
    """Of a transaction's text without its id, to notice a change that isn't a new account name."""
    text = text.replace(account_id, "")
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _read(text: str) -> _Line | None:
    """None for anything that someone else has written there."""
    if not text.startswith(";"):
        return None
    try:
        line = json.loads(text[1:])
    except ValueError:
        return None
    is_ours = isinstance(line, dict) and isinstance(line.get("account"), str)
    return line if is_ours and isinstance(line.get("id", ""), str) else None


def _sent(number: int, line: _Line) -> Sent | None:
    try:
        return Sent(
            number=number,
            account=line["account"],
            id=line["id"],
            day=date.fromisoformat(line["date"]),
            posted=date.fromisoformat(line["posted"]),
            amount=Decimal(line["amount"]),
            asset=line["asset"],
            payee=line["payee"],
            description=line["description"],
            entry=line["entry"],
            written=line.get("written"),
            is_apart=bool(line.get("apart")),
        )
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None
