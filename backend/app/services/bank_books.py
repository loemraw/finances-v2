"""Bringing what a bank says into the books: transactions, moves, and what accounts hold.

Nothing here knows which service it came through.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from itertools import chain

from ..books import (
    EXACT_PLACES,
    Books,
    Draft,
    Entry,
    amounts_of,
    exact_account,
    exactly,
    parse_report,
    table,
    without_lot,
)
from ..money import plain
from ..schemas import BankAccountIn
from .accounts import (
    MONEY_DECIMALS,
    OTHER_DECIMALS,
    accounts_in,
    add_account,
    find,
)
from .bank_answers import BankAccount, BankHolding, BankTransaction
from .bank_journal import FILE, MOST_DAYS_TO_POST, BankJournal, Progress, Sent, fingerprint
from .bank_text import for_a_line, for_a_name
from .connections import Problem
from .errors import ConflictError, DomainError, DomainValidationError, NotFoundError
from .figures import Question, ask_worth, confirm, read_prices, read_quantity, read_worth
from .overview import (
    OWED_KINDS,
    OWNED,
    UNEXPLAINED,
    Identity,
    is_category,
    quantities_command,
    read_quantities,
)
from .places import Neighbor, Place, Updates, find_place
from .unmoved import read_updates

OPENING = "Equity:Opening balances"
_UNKNOWN_OUT = "Expenses:Unknown"
_UNKNOWN_IN = "Income:Unknown"
# Banks may still add transactions to days that a sync has covered.
_OVERLAP = timedelta(days=14)
_MOST_DAYS_OF_A_MOVE = 5
_A_DAY = timedelta(days=1)
# How far apart a transaction and the one that replaces it may be posted.
DAYS_TO_REPLACE = timedelta(days=5)
# How far apart the days of the same purchase may be, at the bank and as entered by hand.
_MOST_DAYS_APART = timedelta(days=3)
_PRICE_PLACES = 10
_CENT = Decimal("0.01")

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Source:
    """A connection to banks, as the books know it."""

    prefix: str  # how the `synced:` tags of its accounts start
    title: str  # what the history calls it
    # Whether a transaction may be replaced there by the same one with another id.
    changes_ids: bool


@dataclass(frozen=True)
class Link:
    """An account in the books that a bank keeps."""

    account: Identity
    reference: str  # which one it is at the bank, as its `synced:` tag says
    progress: Progress

    @property
    def id(self) -> str:
        return self.account.id


@dataclass
class Choice:
    """An account to bring in, and what's known about it."""

    asked: BankAccountIn
    reference: str
    name: str  # at the bank
    balance: Decimal
    is_signed: bool  # see `BankAccount`


@dataclass
class Counts:
    added: int = 0
    moves: int = 0
    # The accounts for which something was recorded that they hold.
    balances: set[str] = field(default_factory=set)

    def __str__(self) -> str:
        parts = [
            (self.added, "new transaction"),
            (self.moves, "move"),
            (len(self.balances), "balance"),
        ]
        return ", ".join(f"{n} {what}{'' if n == 1 else 's'}" for n, what in parts if n)


# Which accounts, and from when on


def try_out(
    books: Books, prefix: str, since: date | None, choices: Sequence[Choice]
) -> dict[str, Link]:
    """The accounts of a connection, by reference, as if the choices were made already.

    Raises if one of them can't be made. That's better known before asking the bank.
    """

    found: dict[str, Link] = {}

    def work(draft: Draft) -> None:
        journal = BankJournal(draft.read(FILE))
        _choose(draft, journal, since, choices)
        found.update(_links(draft, journal, prefix))

    _only_try(books, work)
    return found


def find_refused(
    books: Books, accounts: Sequence[str], work: Callable[[Draft, Collection[str]], object]
) -> dict[str, Problem]:
    """Which of these accounts can't be brought in, and why. `work` brings some of them in.

    It's for when all of them together failed. There are none if it isn't about an account.
    """

    def failure(some: Sequence[str]) -> Exception | None:
        def try_some(draft: Draft) -> None:
            work(draft, some)
            draft.finish()

        try:
            _only_try(books, try_some)
        except Exception as exc:
            if isinstance(exc, DomainError) and not isinstance(exc, DomainValidationError):
                raise
            return exc
        return None

    def among(some: Sequence[str]) -> dict[str, Problem]:
        if not some or (exc := failure(some)) is None:
            return {}
        if len(some) == 1:
            return {some[0]: _failed(exc)}
        half = len(some) // 2
        return among(some[:half]) | among(some[half:])

    return among(accounts) if failure([]) is None else {}


def _failed(exc: Exception) -> Problem:
    if isinstance(exc, DomainValidationError):
        return Problem(message=f"This account couldn't be brought in. {exc}")
    # A mistake in the app. The other accounts are no reason to keep quiet about it.
    _log.error("An account couldn't be brought in", exc_info=exc)
    return Problem(
        message="This account couldn't be brought in, because of a mistake in the app. "
        "Its log says more."
    )


def _only_try(books: Books, work: Callable[[Draft], None]) -> None:
    """Do this with a draft that's never saved."""

    class Done(Exception):
        pass

    def try_it(draft: Draft) -> None:
        work(draft)
        raise Done

    with suppress(Done):
        books.prepare_and_write("Try out", try_it)


def first_day(progress: Progress) -> date:
    """From which day on to ask the bank."""
    if progress.synced is None:
        return progress.since
    return max(progress.since, progress.synced - _OVERLAP)


def _links(draft: Draft, journal: BankJournal, prefix: str = "") -> dict[str, Link]:
    """The accounts that a bank keeps, by which one each is there. Of one connection, or of all."""
    tags_of = draft.accounts()
    identities = accounts_in(draft)
    links: dict[str, Link] = {}
    for name, tags in tags_of.items():
        reference = tags.get("synced", "")
        if reference.startswith(prefix) and name in identities and not identities[name].closed:
            progress = journal.progress(reference)
            if progress is None:
                # Someone took the line out. What's there already mustn't come again.
                first, latest = _continue(draft, name) or (date.today(), None)
                progress = Progress(since=first, continues=latest)
            links.setdefault(reference, Link(identities[name], reference, progress))
    return links


def _choose(
    draft: Draft, journal: BankJournal, since: date | None, choices: Sequence[Choice]
) -> set[str]:
    """Add the new accounts, and tell all of them which one they are at the bank.

    Gives those that get an opening balance: the new ones, and others without any transactions.
    """
    opening: set[str] = set()
    already_here = accounts_in(draft) if choices else {}
    for choice in choices:
        asked, reference = choice.asked, choice.reference
        assert since is not None  # it comes with the choices
        continued: tuple[date, date] | None = None
        before: tuple[str, ...] = ()
        try:
            if asked.new is not None:
                account_id, kind = add_account(draft, asked.new), asked.new.kind
            else:
                account = find(already_here, asked.account or "")
                account_id, kind = account.id, account.kind
                if account.closed is not None:
                    raise ConflictError("This account is archived. Unarchive it first.")
                continued = _continue(draft, account_id)
                if was := draft.accounts().get(account_id, {}).get("synced"):
                    # Whatever has come into it before doesn't come again.
                    before = tuple(n for n in journal.names_of(was) if n != reference)
            asks_owed = kind in OWED_KINDS and not choice.is_signed
            is_known = asked.owed is not None or "owed" in draft.accounts()[account_id]
            if asks_owed and choice.balance > 0 and not is_known:
                raise DomainValidationError("Say whether its balance is what you owe.")
        except (ConflictError, DomainValidationError, NotFoundError) as exc:
            raise type(exc)(f"{for_a_line(choice.name)}: {exc}") from exc
        if continued is None:
            opening.add(account_id)
        draft.tag_account(account_id, {"synced": reference})
        if asks_owed and asked.owed is not None:
            say_owed(draft, account_id, asked.owed)
        journal.set_progress(
            reference,
            since=continued[0] if continued else since,
            synced=None,
            before=before,
            continues=continued[1] if continued else None,
        )
    return opening


def say_owed(draft: Draft, account_id: str, owed: bool) -> None:
    """Whether a positive balance at its bank is what's owed."""
    draft.tag_account(account_id, {"owed": "yes" if owed else "no"})


def _continue(draft: Draft, account_id: str) -> tuple[date, date] | None:
    """From which day on a bank keeps it, and the day of its latest transaction. None without any.

    That's the same day, because more may post on it. But an update or an opening balance has all
    of its day already.
    """
    tomorrow = date.today() + timedelta(days=1)
    account = exact_account(account_id)
    [listed] = draft.outputs(["register", account, "-O", "csv", "-e", str(tomorrow)])
    days = [date.fromisoformat(row["date"]) for row in table(listed)]
    if not days:
        return None
    latest = max(days)
    period = ["-b", str(latest), "-e", str(latest + timedelta(days=1))]
    [printed] = draft.outputs(["print", "-O", "json", account, *period])
    is_whole = any(update.account == account_id for update in read_updates(printed)) or any(
        posting["paccount"] == OPENING
        for entry in parse_report(printed)
        for posting in entry["tpostings"]
    )
    return latest + timedelta(days=1) if is_whole else latest, latest


# Bringing in


def bring_in(
    draft: Draft,
    source: Source,
    accounts: Mapping[str, BankAccount],
    starts: Mapping[str, date],
    since: date | None,
    choices: Sequence[Choice],
    *,
    is_incomplete: bool,
) -> Counts:
    """Put everything that's new into the books. If there's nothing, the draft stays as it was.

    It may be called again with another draft, so it changes nothing else.

    `starts` says from which day on the bank was asked for each account. If the answer is
    incomplete, something may be missing for any of them. An account that isn't whole can't be
    among the choices, because its opening balance would be wrong.
    """
    journal = BankJournal(draft.read(FILE))
    opening = _choose(draft, journal, since, choices)
    everywhere = _links(draft, journal)
    links = {ref: link for ref, link in everywhere.items() if ref.startswith(source.prefix)}
    if any(ref not in starts or first_day(links[ref].progress) < starts[ref] for ref in links):
        # Such as undoing a sync. What the bank said may lack something now.
        raise ConflictError(
            "The books changed during the sync, so nothing was brought in. Sync again."
        )
    present = [(link, accounts[ref]) for ref, link in links.items() if ref in accounts]
    whole = {link.id for link, at in present if not (is_incomplete or at.problem)}

    work = _Work(draft, journal, everywhere)
    for link, at in present:
        first = link.progress.since
        if source.changes_ids:
            # An older one that isn't known may be in the place of one from before what was asked.
            first = starts[link.reference]
            if link.id in whole:
                work.take_replaced(link, at, first)
        work.take(link, at, first)
    kept = [
        (link, at)
        for link, at in present
        # Until someone says what a positive balance means, what the account holds waits.
        if link.id in whole and not link.account.is_everyday and not _asks_owed(link, at)
    ]
    work.write_entries({link.id: at.day for link, at in kept})
    work.open([(link, at) for link, at in present if link.id in opening])
    work.record_holdings(kept, opening)
    work.confirm()

    reached = {
        link.id: _reached(link.progress, at) if link.id in whole else link.progress.synced
        for link, at in present
    }
    is_first = any(reached[link.id] and not link.progress.synced for link, _ in present)
    if choices or is_first or work.has_news:
        for link, _ in present:
            journal.set_progress(
                link.reference,
                since=link.progress.since,
                synced=reached[link.id],
                before=link.progress.before,
                continues=link.progress.continues,
            )
        draft.put(FILE, journal.text())
    summary = str(work.counts)
    draft.message = f"Sync {source.title}: {summary}" if summary else f"Sync {source.title}"
    return work.counts


def _reached(progress: Progress, at: BankAccount) -> date | None:
    """Up to which day an account has everything now.

    The service can't have more than the bank has told it, and the rest may come weeks later.
    """
    known = filter(None, [progress.synced, at.heard])
    return max(known, default=None)


@dataclass
class _Half:
    """A transaction at the bank that may be half of a move."""

    sent: Sent
    link: Link
    is_new: bool
    entry: Entry | None = None


@dataclass(frozen=True)
class _Move:
    left: _Half
    arrived: _Half
    day: date
    place: Place | None  # None if the entry that's there already is in a good one


class _Work:
    def __init__(self, draft: Draft, journal: BankJournal, links: Mapping[str, Link]) -> None:
        self._draft = draft
        self._journal = journal
        self._links = links
        self._new: list[_Half] = []
        self._has_found = False  # something new that was in the books already
        self._questions: list[Question] = []
        # Every asset, as the books spell it. hledger's queries ignore capitals.
        self._assets = {symbol.casefold(): symbol for symbol in draft.symbols()}
        # One of each way to write a number, by account, file, asset and decimals.
        self._samples: dict[tuple[str, int, str, int], Question] = {}
        self.counts = Counts()

    @cached_property
    def _categories(self) -> dict[str, str]:
        """Only asked for if there's something new, because it takes long with years of data."""
        accounts = accounts_in(self._draft)
        [reviewed] = self._draft.outputs(reviewed_command(accounts))
        return last_categories(reviewed, accounts)

    @property
    def has_news(self) -> bool:
        return bool(self._new or self._has_found or self.counts.balances)

    # Transactions

    def take_replaced(self, link: Link, at: BankAccount, start: date) -> None:
        """Give what's new the place of what the bank took back, if it's the same transaction.

        The bank was asked for `DAYS_TO_REPLACE` more than from `start` on.
        """
        gone = [
            sent
            for sent in self._journal.transactions()
            if sent.account == link.reference
            and sent.posted >= start - DAYS_TO_REPLACE
            and sent.id not in at.transactions
        ]
        new = [
            sent
            for sent in at.transactions.values()
            if gone and not self._journal.has(link.reference, sent.id)
        ]
        fitting = [
            (apart, before.number, sent.id)
            for before in gone
            for sent in new
            if before.amount == sent.amount
            and (apart := abs(sent.posted - before.posted)) <= DAYS_TO_REPLACE
        ]
        replaced: set[int] = set()
        used: set[str] = set()
        for _, number, transaction_id in sorted(fitting):
            if number not in replaced and transaction_id not in used:
                self._journal.replace(number, at.transactions[transaction_id])
                replaced.add(number)
                used.add(transaction_id)
        self._has_found = self._has_found or bool(replaced)

    def take(self, link: Link, at: BankAccount, first: date) -> None:
        """Note what a bank sent that isn't in the books yet, and was posted on this day or later.

        `first` is never before the time that the bank keeps the account.
        """
        new = [
            sent
            for sent in at.transactions.values()
            if sent.posted >= first and not self._journal.has(link.reference, sent.id)
        ]
        added: list[tuple[Sent, BankTransaction]] = []
        for sent in sorted(new, key=lambda sent: (sent.day, sent.posted)):
            noted = self._journal.add(link.reference, sent, self._money(at.asset))
            self._new.append(_Half(noted, link, is_new=True))
            added.append((noted, sent))
        if added:
            found = self._find(link, added, at.transactions.keys())
            self._has_found = self._has_found or bool(found)
            self._new = [half for half in self._new if half.sent.number not in found]

    def _find(
        self,
        link: Link,
        added: Sequence[tuple[Sent, BankTransaction]],
        sent_ids: Collection[str],
    ) -> set[int]:
        """Note which of these are in the books already, and give the numbers of their lines.

        `sent_ids` is all that the bank sent.
        """
        former = set(self._journal.names_of(link.reference)[1:])
        earlier = [sent for sent in self._journal.transactions() if sent.account in former]
        earlier_like: defaultdict[tuple[object, ...], list[Sent]] = defaultdict(list)
        for line in earlier:
            if line.id not in sent_ids:
                earlier_like[line.facts].append(line)
        # What's there, as how far off it is, which line it's for, and what tells it from others.
        fitting: list[tuple[timedelta, int, tuple[str, str]]] = [
            # Two purchases alike are common, so for one from a bank all of it has to be the same.
            (abs(sent.day - line.day), sent.number, ("line", str(line.number)))
            for sent, _ in added
            for line in earlier_like[sent.facts]
            if sent.may_be(line)
        ]
        entry_of = {("line", str(line.number)): line.entry for line in earlier}
        named = {line.entry for line in earlier} | {
            sent.entry for sent in self._journal.transactions() if sent.account == link.reference
        }
        unsure = [
            (sent, given.is_day_known) for sent, given in added if link.progress.may_have(given)
        ]
        listed, transfers = (
            self._listed(link, [sent for sent, _ in unsure]) if unsure else ([], set())
        )
        for entry_id, asset, amount, day in listed:
            if entry_id in named:
                continue
            entry_of["entry", entry_id] = entry_id
            for sent, is_day_known in unsure:
                off = sent.day - day
                is_near = abs(off) <= _MOST_DAYS_APART
                if not is_day_known:
                    off = sent.posted - day
                    is_near = timedelta(0) <= off <= MOST_DAYS_TO_POST
                elif not link.progress.had(sent.day) and entry_id not in transfers:
                    # It may as well be another purchase like that one.
                    continue
                if is_near and (sent.asset, sent.amount) == (asset, amount):
                    fitting.append((abs(off), sent.number, ("entry", entry_id)))
        sent_as = {sent.number: sent for sent, _ in added}
        found: set[int] = set()
        used: set[tuple[str, str]] = set()
        for _, number, what in sorted(fitting, key=lambda fit: (fit[2][0] != "line", fit[0])):
            if number not in found and what not in used:
                # Without what was written, because it's not a sync's to change.
                self._journal.became(sent_as[number], entry_of[what], None)
                found.add(number)
                used.add(what)
        return found

    def _listed(
        self, link: Link, unsure: Sequence[Sent]
    ) -> tuple[list[tuple[str, str, Decimal, date]], set[str]]:
        """How much each transaction around these moved in an account, by asset, and on which day.

        Also which of them are only between the person's own accounts.
        """
        first = min(sent.day for sent in unsure) - MOST_DAYS_TO_POST
        last = max(sent.day for sent in unsure) + MOST_DAYS_TO_POST
        options = ["--pivot", "id", "-E", "-O", "csv", "-b", str(first), "-e", str(last)]
        listed, others = self._draft.outputs(
            ["register", exact_account(link.id), *options, *exactly(self._assets.values())],
            ["register", f"not:acct:{OWNED}", *options],
        )
        day_of: dict[str, date] = {}
        moved: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for row in table(listed):
            entry_id = row["account"].strip("()[]")
            day_of.setdefault(entry_id, date.fromisoformat(row["date"]))
            for asset, amount in amounts_of(row["amount"]).items():
                moved[entry_id, asset] += amount
        with_others = {row["account"].strip("()[]") for row in table(others)}
        return [
            (entry_id, asset, amount, day_of[entry_id])
            for (entry_id, asset), amount in moved.items()
        ], day_of.keys() - with_others

    def write_entries(self, recorded: Mapping[str, date]) -> None:
        """`recorded` says for which day `record_holdings` will record what each account holds."""
        pairs = _pairs([*self._new, *self._older_halves()])
        halves = {id(half): half for half in (*self._new, *chain.from_iterable(pairs))}
        groups = [*pairs, *((half,) for half in halves.values())]
        days = days_to_write(
            self._draft, [[(half.sent, half.link.id) for half in group] for group in groups]
        )
        alone = dict(zip(halves, days[len(pairs) :], strict=True))
        moves = self._placed(pairs, days[: len(pairs)], alone, recorded)
        for move in moves:
            self._write_move(move)
        in_moves = {id(half) for move in moves for half in (move.left, move.arrived)}
        for half in self._new:
            if half.link.account.is_everyday and id(half) not in in_moves:
                self._write_single(half, alone[id(half)])
                self.counts.added += 1

    def _placed(
        self,
        pairs: Sequence[tuple[_Half, _Half]],
        days: Sequence[date],
        alone: Mapping[int, date],
        recorded: Mapping[str, date],
    ) -> list[_Move]:
        """Where each move goes, so that its accounts have what they'd have with both halves alone.

        `days` is when each move would be, and `alone` the same for its halves. An update between
        the two can leave no such place, and then they stay two transactions.

        An account that lists nothing has what's recorded last, and that has the half in it. So
        the move has to come before that, or else it would count twice.
        """
        if not pairs:
            return []
        halves = [*chain.from_iterable(pairs)]
        updates = Updates(
            self._draft,
            {half.link.id for half in halves},
            min(half.sent.day for half in halves),
        )

        def around(half: _Half) -> list[Neighbor]:
            account, asset, day = half.link.id, half.sent.asset, alone[id(half)]
            if half.entry:
                return updates.around(half.entry.id, account, asset)
            # What was recorded on the day of one that came earlier has it already.
            return updates.around_new(day if half.is_new else day - _A_DAY, account, asset)

        moves = []
        for (left, arrived), preferred in zip(pairs, days, strict=True):
            both = (left, arrived)
            known = {day for half in both for day in (half.sent.day, half.sent.posted)}
            choices = [preferred, *sorted({min(day, date.today()) for day in known} - {preferred})]
            neighbors: list[Neighbor] = []
            for half in both:
                found = around(half)
                if not half.link.account.is_everyday:
                    found = [one for one in found if not one.is_after]
                    until_today = [
                        one.update.day for one in found if one.update.day <= date.today()
                    ]
                    last = recorded.get(half.link.id) or max(until_today, default=date.min)
                    choices = [day for day in choices if day <= last]
                neighbors += found
            if found_place := find_place(choices, neighbors):
                day, place = found_place
                there = left.entry or arrived.entry
                stays = there is not None and place.has(updates.number_of(there.id))
                moves.append(_Move(left, arrived, day, None if stays else place))
        return moves

    def _older_halves(self) -> list[_Half]:
        """What came earlier and may belong to something new, if nobody has changed it."""
        if not self._new:
            return []
        link_of = {
            name: link
            for link in self._links.values()
            for name in self._journal.names_of(link.reference)
        }
        new = {half.sent.number for half in self._new}
        amounts = {(half.sent.asset, abs(half.sent.amount)) for half in self._new}
        since = min(half.sent.day for half in self._new) - timedelta(days=_MOST_DAYS_OF_A_MOVE)
        earlier = [sent for sent in self._journal.transactions() if sent.number not in new]
        uses: defaultdict[str | None, int] = defaultdict(int)
        for sent in earlier:
            uses[sent.entry] += 1
        found = []
        for sent in earlier:
            link = link_of.get(sent.account)
            if (
                link is None
                or sent.is_apart
                or sent.day < since
                or (sent.asset, abs(sent.amount)) not in amounts
            ):
                continue
            if sent.entry is None:
                # Something inside an account that lists nothing. Or else it was never here.
                if not link.account.is_everyday:
                    found.append(_Half(sent, link, is_new=False))
            elif uses[sent.entry] == 1 and (entry := self._unchanged(sent, link)):
                found.append(_Half(sent, link, is_new=False, entry=entry))
        return found

    def _unchanged(self, sent: Sent, link: Link) -> Entry | None:
        try:
            entry = self._draft.entry(sent.entry or "")
        except NotFoundError:
            return None  # someone deleted it
        return entry if fingerprint(_without_id(entry), link.id) == sent.written else None

    def _write_single(self, half: _Half, day: date) -> None:
        text = compose(half.sent, half.link.id, day, self._draft, self._categories)
        entry_id = self._draft.add(text)
        self._journal.became(half.sent, entry_id, fingerprint(text, half.link.id))
        self._sample(entry_id, half.link, day, half.sent.amount, half.sent.asset)

    def _write_move(self, move: _Move) -> None:
        left, arrived, day, place = move.left, move.arrived, move.day, move.place
        amount, asset = left.sent.amount, left.sent.asset
        text = (
            f"{day} ! {named_move(left.link.account, arrived.link.account)}\n"
            f"    {left.link.id}    {self._draft.amount(amount, asset)}\n"
            f"    {arrived.link.id}"
        )
        # At least one of them is new, so there's one entry to replace at most.
        if there := left.entry or arrived.entry:
            self._draft.replace(there.id, text, expected=there.text)
            entry_id = there.id
            if place:
                self._draft.move(entry_id, **place.ids)
        else:
            # At the end, it's after every update that it has to be after.
            before = place.before.id if place and place.before else None
            entry_id = self._draft.add(text, before=before)
        for half in (left, arrived):
            self._journal.became(half.sent, entry_id, fingerprint(text, half.link.id))
        self.counts.moves += 1
        self._sample(entry_id, left.link, day, amount, asset)

    # What accounts hold

    def open(self, opening: Sequence[tuple[Link, BankAccount]]) -> None:
        """Start everyday accounts so that they end at what the bank says."""
        everyday = [(link, at) for link, at in opening if link.account.is_everyday]
        if not everyday:
            return
        today = date.today()
        [said] = self._draft.outputs(quantities_command(self._assets.values(), today))
        has = read_quantities(said)
        for link, at in everyday:
            asset, holds = self._money(at.asset), _signed(link, at)
            day = link.progress.since - timedelta(days=1)
            # What hledger says has many zeros at its end.
            amount = Decimal(plain(holds - has.get(link.id, {}).get(asset, Decimal(0))))
            if amount:
                self._draft.declare_account(OPENING)
                entry_id = self._draft.add(
                    f"{day} Opening balance\n"
                    f"    {link.id}    {self._draft.amount(amount, asset)}\n"
                    f"    {OPENING}"
                )
                self.counts.balances.add(link.id)
                self._sample(entry_id, link, day, amount, asset)
            self._questions.append(_ends_at(link.id, holds, asset, today))

    def record_holdings(self, kept: Sequence[tuple[Link, BankAccount]], opening: Set[str]) -> None:
        """Record shares, prices and cash where the books have something else."""
        wanted = {link.id: self._wanted(link, at) for link, at in kept}
        prices = self._prices(kept)
        has, worth = self._as_it_is(kept, prices)
        for link, at in kept:
            want, unit = wanted[link.id], self._money(at.asset)
            is_first = link.id in opening
            for asset in {**has[link.id], **want, unit: None}:
                holds = want.get(asset, Decimal(0))
                if holds != has[link.id].get(asset, 0):
                    self._record(link, asset, holds, at.day, is_first=is_first)
        for (day, unit), given in prices.items():
            changed = {asset: p for asset, p in given.items() if worth[day, unit].get(asset) != p}
            for asset, price in changed.items():
                self._draft.set_price(day, asset, price, unit=unit)
            if changed:
                self._questions.append(read_prices(day, changed, unit))
                self.counts.balances |= {
                    link.id
                    for link, at in kept
                    if at.day == day and wanted[link.id].keys() & changed.keys()
                }

    def _wanted(self, link: Link, at: BankAccount) -> dict[str, Decimal]:
        """How much of everything the bank says an account holds. What's not shares is cash."""
        holds: defaultdict[str, Decimal] = defaultdict(Decimal)
        for holding in at.holdings or ():
            holds[self._security(holding)] += holding.shares
        cash = _signed(link, at) - sum((holding.value for holding in at.holdings or ()), Decimal(0))
        if at.cash_decimals is not None:
            cash = round(cash, at.cash_decimals)
        holds[self._money(at.asset)] = cash
        return dict(holds)

    def _prices(
        self, kept: Sequence[tuple[Link, BankAccount]]
    ) -> dict[tuple[date, str], dict[str, Decimal]]:
        """What one of each asset was worth, by day and currency."""
        held: defaultdict[tuple[date, str], defaultdict[str, list[BankHolding]]]
        held = defaultdict(lambda: defaultdict(list))
        for _, at in kept:
            for holding in at.holdings or ():
                held[at.day, self._money(at.asset)][self._security(holding)].append(holding)
        return {
            key: {
                # Several accounts may round it differently, and there's one price a day.
                asset: _price(asset, shares, sum((h.value for h in same), Decimal(0)))
                for asset, same in by_asset.items()
                if (shares := sum((h.shares for h in same), Decimal(0)))
            }
            for key, by_asset in held.items()
        }

    def _as_it_is(
        self,
        kept: Sequence[tuple[Link, BankAccount]],
        prices: Mapping[tuple[date, str], Mapping[str, Decimal]],
    ) -> tuple[dict[str, dict[str, Decimal]], dict[tuple[date, str], dict[str, Decimal]]]:
        """What the books say each account holds, and what assets are worth, on the banks' days."""
        if not kept:
            return {}, {}
        days = sorted({at.day for _, at in kept})
        balances = [quantities_command(self._assets.values(), day) for day in days]
        asked = {key: ask_worth(key[0], [*assets], key[1]) for key, assets in prices.items()}
        answers = self._draft.outputs(
            *balances,
            *(command for command, _ in asked.values()),
            also="".join(also for _, also in asked.values()),
        )
        on_day = {day: read_quantities(said) for day, said in zip(days, answers, strict=False)}
        worth = {
            key: read_worth(answer, [*assets], key[1])
            for (key, assets), answer in zip(prices.items(), answers[len(days) :], strict=True)
        }
        return {link.id: on_day[at.day].get(link.id, {}) for link, at in kept}, worth

    def _record(self, link: Link, asset: str, holds: Decimal, day: date, *, is_first: bool) -> None:
        other = OPENING if is_first else UNEXPLAINED
        self._draft.declare_account(other)
        entry_id = self._draft.add(
            f"{day} {'Opening balance' if is_first else 'Update'}\n"
            f"    {link.id}    = {self._draft.amount(holds, asset)}\n"
            f"    {other}"
        )
        self.counts.balances.add(link.id)
        self._questions.append(read_quantity(entry_id, link.id, holds, asset))

    # Assets

    def _money(self, currency: str) -> str:
        """The currency as the books call it, declared if it's new."""
        return self._known(currency, decimals=MONEY_DECIMALS)

    def _security(self, holding: BankHolding) -> str:
        name = for_a_name(holding.name)
        symbol = for_a_name(holding.symbol) or name or "Something"
        decimals = max(OTHER_DECIMALS, _decimals(holding.shares))
        return self._known(symbol, decimals=decimals, name=name)

    def _known(self, symbol: str, *, decimals: int, name: str = "") -> str:
        known = self._assets.get(symbol.casefold())
        if known is None:
            known = self._assets[symbol.casefold()] = symbol
            self._draft.declare_asset(symbol, decimals=decimals)
            if name and name != symbol:
                self._draft.tag_asset(symbol, {"name": name})
        return known

    # Confirming

    def _sample(self, entry_id: str, link: Link, day: date, amount: Decimal, asset: str) -> None:
        if amount:
            key = (link.id, day.year, asset, _decimals(amount))
            self._samples.setdefault(key, read_quantity(entry_id, link.id, amount, asset))

    def confirm(self) -> None:
        """Have hledger confirm that it reads the figures as they were meant."""
        if questions := [*self._samples.values(), *self._questions]:
            confirm(self._draft, questions)


def _signed(link: Link, at: BankAccount) -> Decimal:
    return link.account.has(at.balance, is_signed=at.is_signed)


def _asks_owed(link: Link, at: BankAccount) -> bool:
    return link.account.asks_owed(at.balance, is_signed=at.is_signed)


def _price(asset: str, shares: Decimal, value: Decimal) -> Decimal:
    """What one is worth, with enough decimals for this many to have this value."""
    places = min(max(_PRICE_PLACES, shares.adjusted() + 4), EXACT_PLACES)
    price = (value / shares).quantize(Decimal(1).scaleb(-places)).normalize()
    if price < 0 or abs(price * shares - value) >= _CENT:
        raise DomainValidationError(
            f"The bank says that {plain(shares)} {asset} are worth {plain(value)}, and no price "
            "fits that."
        )
    return price


def _decimals(number: Decimal) -> int:
    return len(f"{number:f}".partition(".")[2])


def _ends_at(account_id: str, holds: Decimal, asset: str, day: date) -> Question:
    def judge(answer: str) -> None:
        if read_quantities(answer).get(account_id, {}).get(asset, 0) != holds:
            raise DomainValidationError(
                f"{account_id} wouldn't end at what the bank says, so nothing was brought in."
            )

    return Question(quantities_command([asset], day), judge)


# Moves


def _pairs(halves: Sequence[_Half]) -> list[tuple[_Half, _Half]]:
    """The moves among them: what left first, and where it arrived.

    Only if each could be nothing else than half of this one move, and one of them is new.
    """
    alike: defaultdict[tuple[str, Decimal], list[_Half]] = defaultdict(list)
    for half in halves:
        if half.sent.amount:
            alike[half.sent.asset, abs(half.sent.amount)].append(half)

    def could_be_one(left: _Half, arrived: _Half) -> bool:
        return (
            left.link.id != arrived.link.id
            and abs((left.sent.day - arrived.sent.day).days) <= _MOST_DAYS_OF_A_MOVE
            # What happens between two others isn't listed.
            and (left.link.account.is_everyday or arrived.link.account.is_everyday)
        )

    pairs = []
    for group in alike.values():
        leaving = [half for half in group if half.sent.amount < 0]
        arriving = [half for half in group if half.sent.amount > 0]
        for left in leaving:
            partners = [half for half in arriving if could_be_one(left, half)]
            if len(partners) != 1 or not (left.is_new or partners[0].is_new):
                continue
            if sum(could_be_one(other, partners[0]) for other in leaving) == 1:
                pairs.append((left, partners[0]))
    return pairs


# Texts


def days_to_write(draft: Draft, groups: Sequence[Sequence[tuple[Sent, str]]]) -> list[date]:
    """The day for each transaction, given what became of it at the bank and in which account.

    That's when it happened, or for a move when the first half did. But if one of its accounts has
    an update from then up to the day before that half posted, nobody could know of it yet when
    they wrote what the account had. Before that `= amount` it would change nothing, so it gets the
    day it posted.
    """
    first_days = [min(sent.day for sent, _ in group) for group in groups]
    slow = [
        (first, sent, account_id)
        for first, group in zip(first_days, groups, strict=True)
        for sent, account_id in group
        if first < sent.posted
    ]
    if not slow:
        return first_days
    accounts = {exact_account(account_id) for _, _, account_id in slow}
    first = min(day for day, _, _ in slow)
    last = max(sent.posted for _, sent, _ in slow)
    period = ["-b", str(first), "-e", str(last)]
    [printed] = draft.outputs(["print", "-O", "json", *sorted(accounts), *period])
    updates: defaultdict[tuple[str, str], set[date]] = defaultdict(set)
    for update in read_updates(printed):
        updates[update.account, update.asset].add(date.fromisoformat(update.day))

    def day_for(first: date, group: Sequence[tuple[Sent, str]]) -> date:
        late = [
            min(sent.posted, date.today())
            for sent, account_id in group
            if any(first <= day < sent.posted for day in updates[account_id, sent.asset])
        ]
        return max(late, default=first)

    return list(map(day_for, first_days, groups))


def compose(
    sent: Sent, account_id: str, day: date, draft: Draft, categories: Mapping[str, str]
) -> str:
    """The transaction for something that happened in one account, to review if it changed it."""
    payee, description = for_a_line(sent.payee), for_a_line(sent.description)
    payee = payee or description or "No description"
    unknown = _UNKNOWN_IN if sent.amount > 0 else _UNKNOWN_OUT
    category = categories.get(payee.casefold(), unknown)
    draft.declare_account(category)
    text = f"{payee} | {description}" if description and description != payee else payee
    mark = "!" if sent.amount else "*"
    return (
        f"{day} {mark} {_described(text)}\n"
        f"    {account_id}    {draft.amount(sent.amount, sent.asset)}\n"
        f"    {category}"
    )


def named_move(left: Identity, arrived: Identity) -> str:
    """The description of a move between two accounts."""
    names = [left.name, arrived.name]
    if names[0] == names[1]:
        names = [left.title, arrived.title]
    return _described(" → ".join(map(for_a_line, names)))


def _described(text: str) -> str:
    """The description, with an empty code in front if hledger would take its start for one."""
    return f"() {text}" if text.startswith("(") else text


def _without_id(entry: Entry) -> str:
    return entry.text.replace("\r\n", "\n").replace(f"  ; id:{entry.id}", "", 1)


def reviewed_command(accounts: Mapping[str, Identity]) -> list[str]:
    """What `last_categories` reads: where reviewed transactions put what an account got or gave."""
    everyday = [f"not:acct:{exact_account(a.id)}" for a in accounts.values() if a.is_everyday]
    return ["register", "-O", "csv", "status:*", *everyday]


def last_categories(reviewed: str, accounts: Mapping[str, Identity]) -> dict[str, str]:
    """The category last used for each payee, going by reviewed transactions with only one.

    Without any expense or income, it's the only other account, such as a mortgage.
    """
    parts: defaultdict[str, list[dict[str, str]]] = defaultdict(list)
    for row in table(reviewed):
        parts[row["txnidx"]].append(row)
    found = {}
    for rows in parts.values():
        # A posting that takes what's left over may be listed once for each asset.
        names = {without_lot(row["account"].strip("()[]")) for row in rows}
        names = set(filter(is_category, names)) or names
        if len(names) == 1:
            [name] = names
            payee = rows[0]["description"].partition("|")[0].strip()
            if name not in accounts or not accounts[name].closed:
                found[payee.casefold()] = name
    return found
