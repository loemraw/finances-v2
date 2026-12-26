"""Connecting to banks and syncing: what each route about connections does."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import localcontext

from ..books import Books, Draft
from ..config import Settings
from ..money import plain
from ..schemas import (
    AmountOut,
    BankAccountIn,
    BankAccountOut,
    BankAccountsIn,
    ConnectionOut,
    ConnectionsOut,
    ProblemOut,
    SyncOut,
)
from . import simplefin
from .bank_answers import Answer
from .bank_books import Choice, Counts, bring_in, find_refused, say_owed, try_out
from .connections import Connection, Connections, Kept, KeptAccount, Problem
from .errors import (
    ConflictError,
    DomainError,
    DomainValidationError,
    NotFoundError,
    ServiceUnavailableError,
)
from .overview import OWED_KINDS, BanksSaid, identities

# More than any sum of what a bank says has.
_DIGITS = 100
_ASKS_OWED = Problem(
    message="The bank gives a positive balance here. Its balance waits until you say whether "
    "that's what you owe."
)

# What accounts.journal says about each account.
type TagsOf = Mapping[str, Mapping[str, str]]


class Banks:
    """The connections, the service behind them, and the books they fill."""

    def __init__(self, settings: Settings) -> None:
        self._connections = Connections(settings)
        self._base_url = settings.simplefin_base_url

    def said(self) -> BanksSaid:
        """What the banks last said about each account, by what its `synced:` tag says."""
        return {
            f"{_prefix(connection_id)}{account_id}": account
            for connection_id in self._connections.ids()
            for account_id, account in self._connections.kept(connection_id).accounts.items()
        }

    def list(self, books: Books) -> ConnectionsOut:
        tags_of = books.accounts()
        ids = self._connections.ids()
        return ConnectionsOut(
            connections=[_shown(id, self._connections.kept(id), tags_of) for id in ids]
        )

    def connect(self, books: Books, token: str) -> ConnectionOut:
        tags_of = books.accounts()
        connection_id = self._connections.add(self._claim(token))
        with self._connections.using(connection_id) as connection:
            return self._look(connection, tags_of)

    def use_new_token(self, books: Books, connection_id: str, token: str) -> ConnectionOut:
        with self._connections.using(connection_id) as connection:
            tags_of = books.accounts()
            connection.store_access(self._claim(token))
            return self._look(connection, tags_of)

    def disconnect(self, connection_id: str) -> None:
        with self._connections.using(connection_id) as connection:
            connection.remove()

    def bring_in(self, books: Books, connection_id: str, body: BankAccountsIn) -> SyncOut:
        with self._connections.using(connection_id) as connection:
            _refuse_impossible(body.since)
            self._refuse_taken(books, connection_id, body.accounts)
            choices = [_choice(connection, asked) for asked in body.accounts]
            return self._sync(books, connection, body.since, choices)

    def sync(self, books: Books, connection_id: str) -> SyncOut:
        with self._connections.using(connection_id) as connection:
            return self._sync(books, connection, None, [])

    def say_owed(
        self, books: Books, connection_id: str, account_id: str, owed: bool
    ) -> ConnectionOut:
        """Whether a positive balance is what's owed. The next sync goes by it."""
        reference = f"{_prefix(connection_id)}{account_id}"
        with (
            self._connections.using(connection_id) as connection,
            books.write("Say what's owed") as draft,
        ):
            tags_of = draft.accounts()
            name = next((n for n, t in tags_of.items() if t.get("synced") == reference), None)
            if name is None:
                raise NotFoundError("This account isn't brought in. Load the page again.")
            account = identities([name], tags_of)[name]
            if account.kind not in OWED_KINDS:
                raise DomainValidationError(f"{account.title} is neither a card nor a loan.")
            say_owed(draft, name, owed)
            draft.message = (
                f"{account.title}: a positive balance at the bank is "
                f"{'' if owed else 'not '}what's owed"
            )
            return _shown(connection_id, connection.kept, draft.accounts())

    def _claim(self, token: str) -> str:
        address = simplefin.claim_address(token, base_url=self._base_url)
        # The token works once, so nothing that can be known before may fail after.
        self._connections.make_sure_it_can_store()
        return simplefin.claim(address, base_url=self._base_url)

    def _look(self, connection: Connection, tags_of: TagsOf) -> ConnectionOut:
        """What a new access leads to. It's stored by now, so a failure is only a problem."""
        connection.kept.problem = None
        try:
            answer = self._ask(connection, tags_of, {})
        except simplefin.AccessEndedError as exc:
            connection.kept.problem = exc.problem
        except DomainError as exc:
            connection.kept.problem = Problem(message=str(exc))
        else:
            _remember(connection, answer)
        _save_after(connection)
        return _shown(connection.id, connection.kept, tags_of)

    def _sync(
        self, books: Books, connection: Connection, since: date | None, choices: Sequence[Choice]
    ) -> SyncOut:
        if problem := books.problem():
            raise DomainValidationError(problem)
        prefix = _prefix(connection.id)
        starts = try_out(books, prefix, since, choices)
        counts = Counts()
        tags_of: TagsOf = books.accounts()
        try:
            answer = self._ask(
                connection, tags_of, {ref.removeprefix(prefix): day for ref, day in starts.items()}
            )
        except simplefin.AccessEndedError as exc:
            connection.kept.problem = exc.problem
        else:
            accounts = {f"{prefix}{key}": account for key, account in answer.accounts.items()}

            def work(draft: Draft, some: Collection[str] = accounts) -> tuple[Counts, TagsOf]:
                taken = {reference: accounts[reference] for reference in some}
                with localcontext(prec=_DIGITS):
                    counts = bring_in(
                        draft,
                        prefix,
                        taken,
                        starts,
                        since,
                        choices,
                        is_incomplete=answer.is_incomplete,
                    )
                return counts, draft.accounts()

            try:
                # Nobody's own save has to wait for all of a sync.
                counts, tags_of = books.prepare_and_write("Sync SimpleFIN", work)
            except Exception as exc:
                if isinstance(exc, DomainError) and not isinstance(exc, DomainValidationError):
                    raise
                # One account mustn't keep the others from coming in.
                refused = find_refused(books, [ref for ref in starts if ref in accounts], work)
                if not refused:
                    raise
                for reference, reason in refused.items():
                    accounts.pop(reference).problem = reason
                counts, tags_of = books.prepare_and_write("Sync SimpleFIN", work)
            _remember(connection, answer)
            if not (answer.is_incomplete and answer.problem and answer.problem.url):
                connection.kept.synced = datetime.now(UTC)
        _save_after(connection)
        return SyncOut(
            added=counts.added,
            moves=counts.moves,
            balances=len(counts.balances),
            connection=_shown(connection.id, connection.kept, tags_of),
        )

    def _ask(self, connection: Connection, tags_of: TagsOf, starts: Mapping[str, date]) -> Answer:
        prefix = _prefix(connection.id)
        linked = {tags.get("synced", "") for tags in tags_of.values()}
        known = {ref.removeprefix(prefix) for ref in linked if ref.startswith(prefix)}
        return simplefin.fetch(
            connection.access(),
            base_url=self._base_url,
            starts=starts,
            known=known | starts.keys(),
            troubled={key for key, account in connection.kept.accounts.items() if account.problem},
            count_request=lambda needed: connection.count_request(needed=needed),
        )

    def _refuse_taken(
        self, books: Books, connection_id: str, asked: Sequence[BankAccountIn]
    ) -> None:
        """Keep each account with one bank account, and the other way around."""
        said = self.said()
        kept_by = {
            tags["synced"]: name
            for name, tags in books.accounts().items()
            if (known := said.get(tags.get("synced", ""))) and known.is_listed
        }
        for item in asked:
            if name := kept_by.get(f"{_prefix(connection_id)}{item.id}"):
                raise ConflictError(f"This account at the bank is here already, as {name}.")
            if item.account in kept_by.values():
                raise ConflictError(f"{item.account} already gets its transactions from a bank.")
        both = [item.id for item in asked], [item.account for item in asked if item.account]
        if any(count > 1 for listed in both for count in Counter(listed).values()):
            raise ConflictError("Each account can only be chosen once.")


def _prefix(connection_id: str) -> str:
    """How the `synced:` tags of a connection's accounts start."""
    return f"simplefin/{connection_id}/"


def _save_after(connection: Connection) -> None:
    """Save what's known, after what was asked for is done. It mustn't look as if it wasn't."""
    try:
        connection.save()
    except ServiceUnavailableError as exc:
        connection.kept.problem = Problem(message=str(exc))


def _refuse_impossible(since: date) -> None:
    today = date.today()
    # Tomorrow has begun in some browsers before it does on the server.
    if since > today + timedelta(days=1):
        raise DomainValidationError("Choose a date that isn't in the future.")
    if since < today - simplefin.FURTHEST:
        first = today - simplefin.FURTHEST
        raise DomainValidationError(
            f"That's further back than SimpleFIN can be asked in a day. Choose {first} or later."
        )


def _choice(connection: Connection, asked: BankAccountIn) -> Choice:
    account = connection.kept.accounts.get(asked.id)
    if account is None or not account.is_listed:
        raise NotFoundError("The bank doesn't have this account. Load the page again.")
    if account.balance is None or not simplefin.can_be_here(account.asset):
        reason = account.problem.message if account.problem else "It can't be brought in."
        raise DomainValidationError(f"{account.name}: {reason}")
    return Choice(
        asked=asked,
        reference=f"{_prefix(connection.id)}{asked.id}",
        name=account.name,
        balance=account.balance,
    )


def _remember(connection: Connection, answer: Answer) -> None:
    """Keep what the pages show, for the time until the next sync."""
    kept = connection.kept
    before = kept.accounts
    kept.name = answer.name or kept.name
    kept.problem = answer.problem
    kept.accounts = {
        key: KeptAccount(
            name=account.name,
            bank=account.bank,
            asset=account.asset,
            balance=account.balance,
            day=str(account.day),
            holdings=len(account.holdings),
            problem=account.problem,
        )
        for key, account in answer.accounts.items()
    }
    for key, unreadable in answer.unreadable.items():
        last = before.get(key)
        if last and last.balance is not None:
            now = {"problem": unreadable.problem, "is_listed": True}
            kept.accounts[key] = last.model_copy(update=now)
        else:
            kept.accounts[key] = KeptAccount(
                name=unreadable.name,
                bank=unreadable.bank,
                asset=unreadable.asset,
                balance=None,
                day=None,
                holdings=0,
                problem=unreadable.problem,
            )
    for key, last in before.items():
        if gone := answer.missing.get(key):
            now = {"problem": gone, "is_listed": False}
            kept.accounts[key] = last.model_copy(update=now)


def _shown(connection_id: str, kept: Kept, tags_of: TagsOf) -> ConnectionOut:
    here = {tags["synced"]: name for name, tags in tags_of.items() if tags.get("synced")}
    known = identities(here.values(), tags_of)
    accounts = []
    for key, account in kept.accounts.items():
        name = here.get(f"{_prefix(connection_id)}{key}")
        identity = known[name] if name is not None else None
        owed = identity.owed if identity else None
        balance, asks_owed = None, False
        if account.balance is not None:
            quantity = plain(-account.balance if owed else account.balance)
            balance = AmountOut(asset=account.asset, quantity=quantity)
            asks_owed = identity is not None and identity.asks_owed(account.balance)
        problem = account.problem or (_ASKS_OWED if asks_owed else None)
        accounts.append(
            BankAccountOut(
                id=key,
                name=account.name,
                bank=account.bank,
                balance=balance,
                balance_date=account.day,
                holdings=account.holdings,
                account=name,
                problem=_problem(problem),
                owed=owed,
                asks_owed=asks_owed,
            )
        )
    return ConnectionOut(
        id=connection_id,
        provider="simplefin",
        name=kept.name,
        synced=kept.synced,
        problem=_problem(kept.problem),
        accounts=accounts,
    )


def _problem(problem: Problem | None) -> ProblemOut | None:
    return ProblemOut(message=problem.message, url=problem.url) if problem else None
