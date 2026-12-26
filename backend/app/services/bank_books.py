"""Bringing what a bank says into the books: transactions, moves, and what accounts hold.

Nothing here knows which service it came through.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from ..books import Books, Draft, Entry, exact_name, exactly, table
from ..schemas import BankAccountIn
from .accounts import (
    MONEY_DECIMALS,
    OTHER_DECIMALS,
    OWED_KINDS,
    accounts_in,
    add_account,
    find,
    titled,
)
from .bank_answers import BankAccount, BankHolding
from .bank_journal import FILE, BankJournal, Progress, Sent, fingerprint
from .bank_text import for_a_line, for_a_name
from .errors import ConflictError, DomainValidationError, NotFoundError
from .figures import Question, ask_worth, confirm, read_prices, read_quantity, read_worth
from .overview import OWNED, UNEXPLAINED, Identity

OPENING = "Equity:Opening balances"
_UNKNOWN_OUT = "Expenses:Unknown"
_UNKNOWN_IN = "Income:Unknown"
# What `last_categories` reads.
REVIEWED = ["register", "-O", "csv", "status:*", "^(Income|Expenses):"]
# Banks may still add transactions to days that a sync has covered.
_OVERLAP = timedelta(days=14)
_MOST_DAYS_OF_A_MOVE = 5
# A market value has two decimals, so this is enough to get back to it from the price.
_PRICE = Decimal("1e-10")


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
) -> dict[str, date]:
    """From which day on to ask for each account, as if the choices were made already.

    Raises if one of them can't be made. That's better known before asking the bank.
    """

    class Done(Exception):
        pass

    starts: dict[str, date] = {}
    try:
        with books.write("Try out") as draft:
            journal = BankJournal(draft.read(FILE))
            _choose(draft, journal, since, choices)
            for reference, link in _links(draft, journal, prefix).items():
                starts[reference] = _start(link.progress)
            raise Done  # so that nothing is saved
    except Done:
        return starts


def _start(progress: Progress) -> date:
    if progress.synced is None:
        return progress.since
    return max(progress.since, progress.synced - _OVERLAP)


def _links(draft: Draft, journal: BankJournal, prefix: str) -> dict[str, Link]:
    """The accounts that a connection keeps, by which one each is at the bank."""
    tags_of = draft.accounts()
    identities = accounts_in(draft)
    links: dict[str, Link] = {}
    for name, tags in tags_of.items():
        reference = tags.get("synced", "")
        if reference.startswith(prefix) and name in identities and not identities[name].closed:
            progress = journal.progress(reference)
            if progress is None:
                # Someone took the line out. What's there already mustn't come again.
                progress = Progress(since=_after_latest(draft, name) or date.today())
            links.setdefault(reference, Link(identities[name], reference, progress))
    return links


def _choose(
    draft: Draft, journal: BankJournal, since: date | None, choices: Sequence[Choice]
) -> None:
    """Add the new accounts, and tell all of them which one they are at the bank."""
    already_here = accounts_in(draft) if choices else {}
    for choice in choices:
        asked, reference = choice.asked, choice.reference
        assert since is not None  # it comes with the choices
        first = since
        before: tuple[str, ...] = ()
        try:
            if asked.new is not None:
                account_id, kind = add_account(draft, asked.new), asked.new.kind
            else:
                account = find(already_here, asked.account or "")
                account_id, kind = account.id, account.kind
                if account.closed is not None:
                    raise ConflictError("This account is archived. Unarchive it first.")
                first = _after_latest(draft, account_id) or since
                if was := draft.accounts().get(account_id, {}).get("synced"):
                    # Whatever has come into it before doesn't come again.
                    before = tuple(n for n in journal.names_of(was) if n != reference)
            if kind in OWED_KINDS and choice.balance > 0 and asked.owed is None:
                raise DomainValidationError("Say whether its balance is what you owe.")
        except (ConflictError, DomainValidationError, NotFoundError) as exc:
            raise type(exc)(f"{for_a_line(choice.name)}: {exc}") from exc
        is_turned = asked.owed and kind in OWED_KINDS
        draft.tag_account(account_id, {"synced": reference, "owed": "" if is_turned else None})
        journal.set_progress(reference, since=first, synced=None, before=before)


def _after_latest(draft: Draft, account_id: str) -> date | None:
    """The day after its latest transaction. None if it has none yet."""
    tomorrow = date.today() + timedelta(days=1)
    until = ["-e", str(tomorrow)]
    [listed] = draft.outputs(["register", exact_name(account_id), "-O", "csv", *until])
    days = [date.fromisoformat(row["date"]) for row in table(listed)]
    return max(days) + timedelta(days=1) if days else None


# Bringing in


def bring_in(
    draft: Draft,
    prefix: str,
    accounts: Mapping[str, BankAccount],
    starts: Mapping[str, date],
    since: date | None,
    choices: Sequence[Choice],
) -> Counts:
    """Put everything that's new into the books. If there's nothing, the draft stays as it was.

    `starts` says from which day on the bank was asked for each account.
    """
    started = datetime.now(UTC)
    journal = BankJournal(draft.read(FILE))
    [reviewed, used] = draft.outputs(REVIEWED, ["accounts", "--used", OWNED])
    _choose(draft, journal, since, choices)
    links = _links(draft, journal, prefix)
    if any(ref not in starts or _start(links[ref].progress) < starts[ref] for ref in links):
        # Such as undoing a sync. What the bank said may lack something now.
        raise ConflictError(
            "The books changed during the sync, so nothing was brought in. Sync again."
        )
    present = [(link, accounts[ref]) for ref, link in links.items() if ref in accounts]
    # A first sync that isn't complete would leave the opening balance wrong, so it waits.
    ready = [(link, at) for link, at in present if link.progress.synced or not at.problem]
    is_empty = {link.id for link, _ in ready} - set(used.splitlines())

    work = _Work(draft, journal, links, last_categories(reviewed))
    for link, at in ready:
        work.take(link, at)
    work.write_entries()
    for link, at in ready:
        if link.account.is_everyday and link.id in is_empty and not link.progress.synced:
            work.open(link, at)
    kept = [(link, at) for link, at in ready if not link.account.is_everyday and not at.problem]
    work.record_holdings(kept, is_empty)
    work.confirm()

    is_first = any(not link.progress.synced and not at.problem for link, at in ready)
    if choices or is_first or work.has_news:
        for link, at in ready:
            if not at.problem:
                journal.set_progress(
                    link.reference,
                    since=link.progress.since,
                    synced=started,
                    before=link.progress.before,
                )
        draft.put(FILE, journal.text())
    summary = str(work.counts)
    draft.message = f"Sync SimpleFIN: {summary}" if summary else "Sync SimpleFIN"
    return work.counts


@dataclass
class _Half:
    """A transaction at the bank that may be half of a move."""

    sent: Sent
    link: Link
    is_new: bool
    entry: Entry | None = None


class _Work:
    def __init__(
        self,
        draft: Draft,
        journal: BankJournal,
        links: Mapping[str, Link],
        categories: Mapping[str, str],
    ) -> None:
        self._draft = draft
        self._journal = journal
        self._links = links
        self._categories = categories
        self._new: list[_Half] = []
        self._questions: list[Question] = []
        # Every asset, as the books spell it. hledger's queries ignore capitals.
        self._assets = {symbol.casefold(): symbol for symbol in draft.names().assets}
        # One of each way to write a number, by file, asset and decimals.
        self._samples: dict[tuple[int, str, int], tuple[str, Decimal]] = {}
        self.counts = Counts()

    @property
    def has_news(self) -> bool:
        return bool(self._new or self.counts.balances)

    # Transactions

    def take(self, link: Link, at: BankAccount) -> None:
        """Note what a bank sent that isn't in the books yet."""
        new = [
            sent
            for sent in at.transactions.values()
            if sent.posted >= link.progress.since and not self._journal.has(link.reference, sent.id)
        ]
        for sent in sorted(new, key=lambda sent: (sent.day, sent.posted)):
            noted = self._journal.add(link.reference, sent, self._money(at.asset))
            self._new.append(_Half(noted, link, is_new=True))

    def write_entries(self) -> None:
        pairs = _pairs([*self._new, *self._older_halves()])
        in_moves = {id(half) for pair in pairs for half in pair}
        for left, arrived in pairs:
            self._write_move(left, arrived)
        for half in self._new:
            if half.link.account.is_everyday and id(half) not in in_moves:
                self._write_single(half)
                self.counts.added += 1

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

    def _write_single(self, half: _Half) -> None:
        text = compose(half.sent, half.link.id, self._draft, self._categories)
        entry_id = self._draft.add(text)
        self._journal.became(half.sent, entry_id, fingerprint(text, half.link.id))
        self._sample(entry_id, half.sent.day, half.sent.amount, half.sent.asset)

    def _write_move(self, left: _Half, arrived: _Half) -> None:
        day = min(left.sent.day, arrived.sent.day)
        names = [half.link.account.name for half in (left, arrived)]
        if names[0] == names[1]:
            names = [titled(h.link.account.name, h.link.account.bank) for h in (left, arrived)]
        amount, asset = left.sent.amount, left.sent.asset
        text = (
            f"{day} ! {_described(' → '.join(map(for_a_line, names)))}\n"
            f"    {left.link.id}    {self._draft.amount(amount, asset)}\n"
            f"    {arrived.link.id}"
        )
        # At least one of them is new, so there's one entry to replace at most.
        if there := left.entry or arrived.entry:
            self._draft.replace(there.id, text, expected=there.text)
            entry_id = there.id
        else:
            entry_id = self._draft.add(text)
        for half in (left, arrived):
            self._journal.became(half.sent, entry_id, fingerprint(text, half.link.id))
        self.counts.moves += 1
        self._sample(entry_id, day, amount, asset)

    # What accounts hold

    def open(self, link: Link, at: BankAccount) -> None:
        """Start a new account so that it ends at what the bank says."""
        asset = self._money(at.asset)
        holds = _signed(link, at)
        came = (half.sent.amount for half in self._new if half.link is link)
        opening = holds - sum(came, Decimal(0))
        day = link.progress.since - timedelta(days=1)
        self._draft.declare_account(OPENING)
        entry_id = self._draft.add(
            f"{day} Opening balance\n"
            f"    {link.id}    {self._draft.amount(opening, asset)}\n"
            f"    {OPENING}"
        )
        self.counts.balances.add(link.id)
        self._sample(entry_id, day, opening, asset)
        self._questions.append(_ends_at(link.id, holds, asset))

    def record_holdings(self, kept: Sequence[tuple[Link, BankAccount]], is_empty: set[str]) -> None:
        """Record shares, prices and cash where the books have something else."""
        wanted = {link.id: self._wanted(link, at) for link, at in kept}
        prices = self._prices(kept)
        has, worth = self._as_it_is(kept, prices)
        for link, at in kept:
            want, unit = wanted[link.id], self._money(at.asset)
            is_first = link.id in is_empty and not link.progress.synced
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
        for holding in at.holdings:
            holds[self._security(holding)] += holding.shares
        holds[self._money(at.asset)] = _signed(link, at) - sum(
            (holding.value for holding in at.holdings), Decimal(0)
        )
        return dict(holds)

    def _prices(
        self, kept: Sequence[tuple[Link, BankAccount]]
    ) -> dict[tuple[date, str], dict[str, Decimal]]:
        """What one of each asset was worth, by day and currency."""
        held: defaultdict[tuple[date, str], defaultdict[str, list[BankHolding]]]
        held = defaultdict(lambda: defaultdict(list))
        for _, at in kept:
            for holding in at.holdings:
                held[at.day, self._money(at.asset)][self._security(holding)].append(holding)
        return {
            key: {
                # Several accounts may round it differently, and there's one price a day.
                asset: abs(sum(h.value for h in same) / shares).quantize(_PRICE).normalize()
                for asset, same in by_asset.items()
                if (shares := sum(h.shares for h in same))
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
        layout = ["-N", "--flat", "-O", "csv", "--layout", "bare"]
        exact = exactly([*self._assets.values()])
        balances = [
            ["balance", *layout, *exact, OWNED, "-e", str(day + timedelta(days=1))] for day in days
        ]
        asked = {key: ask_worth(key[0], [*assets], key[1]) for key, assets in prices.items()}
        answers = self._draft.outputs(
            *balances,
            *(command for command, _ in asked.values()),
            also="".join(also for _, also in asked.values()),
        )
        on_day: dict[date, dict[str, dict[str, Decimal]]] = {}
        for day, answer in zip(days, answers, strict=False):
            holds: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
            for row in table(answer):
                holds[row["account"]][row["commodity"]] = Decimal(row["balance"])
            on_day[day] = holds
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
        self._questions.append(read_quantity(entry_id, holds, asset))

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

    def _sample(self, entry_id: str, day: date, amount: Decimal, asset: str) -> None:
        if amount:
            self._samples.setdefault((day.year, asset, _decimals(amount)), (entry_id, amount))

    def confirm(self) -> None:
        """Have hledger confirm that it reads the figures as they were meant."""
        samples = [
            read_quantity(entry_id, amount, asset)
            for (_, asset, _), (entry_id, amount) in self._samples.items()
        ]
        if questions := [*samples, *self._questions]:
            confirm(self._draft, questions)


def _signed(link: Link, at: BankAccount) -> Decimal:
    return -at.balance if link.account.is_owed_as_positive else at.balance


def _decimals(number: Decimal) -> int:
    return len(f"{number:f}".partition(".")[2])


def _ends_at(account_id: str, holds: Decimal, asset: str) -> Question:
    def judge(answer: str) -> None:
        found = {row["commodity"]: Decimal(row["balance"]) for row in table(answer)}
        if found.get(asset, Decimal(0)) != holds:
            raise DomainValidationError(
                f"{account_id} wouldn't end at what the bank says, so nothing was brought in."
            )

    layout = ["-N", "--flat", "-O", "csv", "--layout", "bare", *exactly([asset])]
    return Question(["balance", exact_name(account_id), *layout], judge)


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


def compose(sent: Sent, account_id: str, draft: Draft, categories: Mapping[str, str]) -> str:
    """The transaction for something that happened in one account, to review."""
    payee, description = for_a_line(sent.payee), for_a_line(sent.description)
    payee = payee or description or "No description"
    unknown = _UNKNOWN_IN if sent.amount > 0 else _UNKNOWN_OUT
    category = categories.get(payee.casefold(), unknown)
    draft.declare_account(category)
    text = f"{payee} | {description}" if description and description != payee else payee
    return (
        f"{sent.day} ! {_described(text)}\n"
        f"    {account_id}    {draft.amount(sent.amount, sent.asset)}\n"
        f"    {category}"
    )


def _described(text: str) -> str:
    """The description, with an empty code in front if hledger would take its start for one."""
    return f"() {text}" if text.startswith("(") else text


def _without_id(entry: Entry) -> str:
    return entry.text.replace("\r\n", "\n").replace(f"  ; id:{entry.id}", "", 1)


def last_categories(reviewed: str) -> dict[str, str]:
    """The category last used for each payee, going by reviewed transactions with only one."""
    parts: defaultdict[str, list[dict[str, str]]] = defaultdict(list)
    for row in table(reviewed):
        parts[row["txnidx"]].append(row)
    found = {}
    for rows in parts.values():
        # A posting that takes what's left over may be listed once for each asset.
        if len({row["account"] for row in rows}) == 1:
            payee = rows[0]["description"].partition("|")[0].strip()
            found[payee.casefold()] = rows[0]["account"].strip("()[]")
    return found
