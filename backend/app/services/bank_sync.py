"""Connecting to banks and syncing: what each route about connections does.

It's the same for every service. What's special about one is behind `BankService`.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import localcontext
from threading import Event

from ..books import Books, Draft
from ..config import Settings
from ..schemas import (
    AlertsOut,
    BankAccountIn,
    BankAccountsIn,
    ConnectionOut,
    ConnectionsOut,
    LastSyncOut,
    LinkOut,
    LinksFinishedOut,
    PlaidOut,
    Provider,
    SyncOut,
)
from .alerts import alerts_about
from .bank_answers import Answer, can_be_here
from .bank_books import (
    Choice,
    Counts,
    Link,
    Source,
    bring_in,
    find_refused,
    first_day,
    say_owed,
    try_out,
)
from .bank_service import Asked, BankService, BankTroubleError
from .bank_shown import TagsOf, how_shared, remember, shown
from .connections import Connection, Connections, Kept, KeptAccount, Links, OpenLink, Problem
from .errors import (
    ConflictError,
    DomainError,
    DomainValidationError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from .overview import OWED_KINDS, BanksSaid, identities
from .plaid import Connected, LinkOverError, Plaid
from .schedule import next_time
from .simplefin import SimpleFin

logger = logging.getLogger(__name__)

# More than any sum of what a bank says has.
_DIGITS = 100
_SAY_OWED = Problem(
    message="The bank gives a positive balance here now. Say whether that's what you owe."
)

_BROKEN = "The sync failed because of a mistake in the app. Its log says more."


class Banks:
    """The connections, the services behind them, and the books they fill."""

    def __init__(self, settings: Settings) -> None:
        self._connections = Connections(settings)
        self._links = Links(settings)
        self._sync_times = settings.sync_time_list()
        self._syncing: set[str] = set()
        self._waiting: set[str] = set()  # those of them that wait for the bank
        self._simplefin = SimpleFin(settings.simplefin_base_url)
        self._plaid = Plaid(settings)
        self._services: Mapping[Provider, BankService] = {
            service.provider: service for service in (self._simplefin, self._plaid)
        }

    def said(self) -> BanksSaid:
        """What the banks last said about each account, by what its `synced:` tag says."""
        return {
            f"{self._source(connection_id, kept).prefix}{key}": account
            for connection_id in self._connections.ids()
            for kept in [self._connections.kept(connection_id)]
            for key, account in kept.accounts.items()
        }

    def overview(self, books: Books) -> ConnectionsOut:
        tags_of = books.accounts()
        # First, so that a bank that's connected meanwhile is either waited for or listed.
        waiting = self._is_waiting()
        ids = self._connections.ids()
        return ConnectionsOut(
            connections=[self._shown(id, self._connections.kept(id), tags_of) for id in ids],
            plaid=PlaidOut(
                ready=self._plaid.is_ready,
                sandbox=self._plaid.is_sandbox,
                waiting=waiting,
            ),
        )

    def alerts(self, books: Books) -> AlertsOut:
        tags_of = books.accounts()
        return AlertsOut(
            alerts=[
                alert
                for connection_id in self._connections.ids()
                for kept in [self._connections.kept(connection_id)]
                for alert in alerts_about(
                    connection_id,
                    self._source(connection_id, kept).prefix,
                    kept,
                    tags_of,
                    syncs_soon=kept.wants_sync and bool(self._sync_times),
                )
            ]
        )

    def connect(self, books: Books, token: str) -> ConnectionOut:
        """Connect SimpleFIN with a setup token."""
        tags_of = books.accounts()
        connection_id = self._connections.add(self._claim(token), Kept())
        with self._connections.using(connection_id) as connection:
            return self._look(connection, tags_of)

    def use_new_token(self, books: Books, connection_id: str, token: str) -> ConnectionOut:
        with self._connections.using(connection_id) as connection:
            if connection.kept.provider != self._simplefin.provider:
                raise ConflictError("Only a connection to SimpleFIN can get a new setup token.")
            tags_of = books.accounts()
            connection.store_access(self._claim(token))
            return self._look(connection, tags_of, may_sync_again=True)

    def disconnect(self, connection_id: str) -> str | None:
        """Forget a connection. Says what the person has to know, if there's anything."""
        with self._connections.using(connection_id) as connection:
            note = self._services[connection.kept.provider].end(connection.access)
            connection.remove()
        return note

    # Plaid's page

    def start_link(self, connection_id: str | None) -> LinkOut:
        """Plaid's page for another bank, or else for this connection."""
        # What comes out of it can't be had again, so nothing that can be known before may fail.
        self._connections.make_sure_it_can_store()
        if connection_id is None:
            link = self._plaid.new_link()
        else:
            with self._connections.using(connection_id) as connection:
                kept = connection.kept
                if kept.provider != self._plaid.provider:
                    raise ConflictError("This bank isn't connected with Plaid.")
                wants_login = kept.problem is not None and kept.problem.needs_login
                link = self._plaid.link_again(connection.access(), choose_accounts=not wants_login)
        self._links.add(link.token, connection_id, link.expires)
        return LinkOut(url=link.url, expires=link.expires)

    def finish_links(self, books: Books) -> LinksFinishedOut:
        """See what people did at the pages that are open, and connect what they chose."""
        tags_of = books.accounts()
        connections: list[ConnectionOut] = []
        gave_up = False
        gave_up_on: str | None = None
        failure: DomainError | None = None
        with self._links.in_use:
            for link in self._links.open():
                finish = self._finish_new if link.connection is None else self._finish_again
                try:
                    done, was_given_up = finish(link, tags_of)
                except DomainError as exc:
                    failure = exc  # the other ones may lead to something
                    continue
                connections += done
                if was_given_up:
                    gave_up, gave_up_on = True, link.connection
            waiting = self._is_waiting()
        if failure and not connections and not gave_up:
            raise failure
        return LinksFinishedOut(
            connections=connections, gave_up=gave_up, gave_up_on=gave_up_on, waiting=waiting
        )

    def _is_waiting(self) -> bool:
        return any(link.is_waiting for link in self._links.open())

    def _finish_new(self, link: OpenLink, tags_of: TagsOf) -> tuple[list[ConnectionOut], bool]:
        """The connections it led to, and whether someone has given up since the last time."""
        try:
            visits = self._plaid.visits(link.token)
        except LinkOverError:
            self._links.remove(link)
            return [], False
        if not visits.connected:
            return [], self._note_given_up(link, visits.given_up, visits.is_given_up)
        try:
            ids = [self._add(connected) for connected in visits.connected]
        except LinkOverError:
            # Nobody asked in time.
            self._links.remove(link)
            return [], True
        self._links.remove(link)
        found = []
        for connection_id in ids:
            with self._connections.using(connection_id) as connection:
                found.append(self._look(connection, tags_of))
        return found, False

    def _add(self, connected: Connected) -> str:
        """Store the access to a bank before anything else, and return the connection's id."""
        new = self._plaid.exchange(connected.public_token)
        for connection_id in self._connections.ids():
            if new.item and self._connections.kept(connection_id).item == new.item:
                return connection_id  # stored just before the app was stopped
        kept = Kept(provider=self._plaid.provider, name=connected.bank, item=new.item)
        return self._connections.add(new.access, kept)

    def _finish_again(self, link: OpenLink, tags_of: TagsOf) -> tuple[list[ConnectionOut], bool]:
        """The same for a connection that was there before."""
        assert link.connection is not None
        try:
            visits = self._plaid.visits(link.token)
            with self._connections.using(link.connection) as connection:
                if not visits.is_through:
                    return [], self._note_given_up(link, visits.given_up, visits.is_given_up)
                problem = connection.kept.problem
                found = self._look(
                    connection,
                    tags_of,
                    began=visits.started,
                    may_sync_again=problem is not None and problem.needs_login,
                )
        except (LinkOverError, NotFoundError):
            self._links.remove(link)
            return [], False
        except ConflictError:
            return [], False  # it's syncing, so this is for later
        self._links.remove(link)
        # Any other problem isn't about what someone did there.
        needs_login = found.problem is not None and found.problem.needs_login
        return ([], True) if needs_login else ([found], False)

    def _note_given_up(self, link: OpenLink, given_up: int, is_given_up: bool) -> bool:
        """Remember it, because it's only told once. They may go on at the same page."""
        if (link.given_up, link.is_given_up) != (given_up, is_given_up):
            now = {"given_up": given_up, "is_given_up": is_given_up}
            self._links.save(link.model_copy(update=now))
        return is_given_up and given_up > link.given_up

    # Syncing

    def bring_in(self, books: Books, connection_id: str, body: BankAccountsIn) -> SyncOut:
        with self._connections.using(connection_id) as connection:
            source = self._source(connection_id, connection.kept)
            _refuse_impossible(self._services[connection.kept.provider], body.since)
            self._refuse_taken(books, source.prefix, body.accounts)
            choices = [_choice(connection, source.prefix, asked) for asked in body.accounts]
            return self._sync(books, connection, body.since, choices)

    def sync(self, books: Books, connection_id: str) -> SyncOut:
        with self._connections.using(connection_id) as connection:
            return self._sync(books, connection, None, [])

    def sync_due(self, books: Books, since: datetime, is_over: Event) -> None:
        """Sync each connection at which that hasn't been tried since then."""
        for connection_id in self._connections.ids():
            if is_over.is_set():
                return
            try:
                with self._connections.using(connection_id) as connection:
                    # There may be nothing to update, and then it would be in the way of "Bring in".
                    if _is_due(connection.kept, since) and self._here(books, connection) != set():
                        self._sync(books, connection, None, [])
            except Exception as exc:
                if _is_untried(exc):
                    continue  # it will be in a minute
                if isinstance(exc, DomainError):
                    logger.warning("A sync failed: %s", exc)
                else:
                    logger.exception("A sync failed.")

    def say_owed(
        self, books: Books, connection_id: str, account_id: str, owed: bool
    ) -> ConnectionOut:
        """Whether a positive balance is what's owed. The next sync goes by it."""
        with (
            self._connections.using(connection_id) as connection,
            books.write("Say what's owed") as draft,
        ):
            reference = f"{self._source(connection_id, connection.kept).prefix}{account_id}"
            tags_of = draft.accounts()
            name = next((n for n, t in tags_of.items() if t.get("synced") == reference), None)
            if name is None:
                raise NotFoundError("This account isn't brought in. Load the page again.")
            account = identities([name], tags_of)[name]
            said = connection.kept.accounts.get(account_id)
            if said is not None and said.is_signed:
                raise ConflictError("The bank says itself what's owed.")
            if account.kind not in OWED_KINDS:
                raise DomainValidationError(f"{account.title} is neither a card nor a loan.")
            say_owed(draft, name, owed)
            draft.message = (
                f"{account.title}: a positive balance at the bank is "
                f"{'' if owed else 'not '}what's owed"
            )
            return self._shown(connection_id, connection.kept, draft.accounts())

    def _source(self, connection_id: str, kept: Kept) -> Source:
        return self._services[kept.provider].source(connection_id, kept.name)

    def _shown(self, connection_id: str, kept: Kept, tags_of: TagsOf) -> ConnectionOut:
        prefix = self._source(connection_id, kept).prefix
        syncs_by_itself = bool(_to_sync(tags_of, prefix))
        return shown(
            connection_id,
            prefix,
            kept,
            tags_of,
            next_sync=next_time(self._sync_times, datetime.now(UTC)) if syncs_by_itself else None,
            is_syncing=connection_id in self._syncing,
            is_waiting=connection_id in self._waiting,
        )

    def _claim(self, token: str) -> str:
        address = self._simplefin.claim_address(token)
        # The token works once, so nothing that can be known before may fail after.
        self._connections.make_sure_it_can_store()
        return self._simplefin.claim(address)

    def _look(
        self,
        connection: Connection,
        tags_of: TagsOf,
        *,
        began: datetime | None = None,
        may_sync_again: bool = False,
    ) -> ConnectionOut:
        """What a new access leads to. It's stored by now, so a failure is only a problem."""
        connection.kept.problem = None
        try:
            answer = self._ask(connection, tags_of, {}, [])
        except BankTroubleError as exc:
            connection.kept.problem = exc.problem
        except DomainError as exc:
            connection.kept.problem = Problem(message=str(exc))
        else:
            remember(connection.kept, answer, began=began)
            if may_sync_again and not (answer.problem and answer.problem.needs):
                connection.kept.wants_sync = True
        _save_after(connection)
        return self._shown(connection.id, connection.kept, tags_of)

    def _sync(
        self, books: Books, connection: Connection, since: date | None, choices: Sequence[Choice]
    ) -> SyncOut:
        links: dict[str, Link] | None = None
        self._syncing.add(connection.id)
        try:
            # The bank isn't asked if what it says can't go anywhere.
            connection.save()
            if problem := books.problem():
                raise DomainValidationError(problem)
            prefix = self._source(connection.id, connection.kept).prefix
            links = try_out(books, prefix, since, choices)
            counts, tags_of = self._bring(books, connection, links, since, choices)
        except Exception as exc:
            # What someone chose may be refused before anything is tried.
            if _is_untried(exc) or (choices and links is None):
                raise
            kept = connection.kept
            if not (kept.problem and kept.problem.needs):  # what someone has to do stays
                kept.problem = Problem(
                    message=str(exc) if isinstance(exc, DomainError) else _BROKEN
                )
            here = links.keys() if links is not None else self._here(books, connection) or set()
            left_out = here - {choice.reference for choice in choices}
            _note(connection, datetime.now(UTC), Counts(), left_out=len(left_out))
            raise
        finally:
            self._syncing.discard(connection.id)
            self._waiting.discard(connection.id)
        return SyncOut(
            added=counts.added,
            moves=counts.moves,
            balances=len(counts.balances),
            connection=self._shown(connection.id, connection.kept, tags_of),
        )

    def _bring(
        self,
        books: Books,
        connection: Connection,
        links: dict[str, Link],
        since: date | None,
        choices: Sequence[Choice],
    ) -> tuple[Counts, TagsOf]:
        """Ask the bank and bring in what's new, and note at the connection how that went."""
        prefix = self._source(connection.id, connection.kept).prefix
        behind = set(links)
        # An account that was another one at the bank stays that one if it can't come in.
        is_here = any(choice.asked.account for choice in choices)
        asked = {**(try_out(books, prefix, None, []) if is_here else {}), **links}
        starts = {reference: first_day(link.progress) for reference, link in asked.items()}
        for choice in choices:
            connection.kept.accounts[choice.asked.id].problem = None  # it may be over
        coming: list[Choice] = []
        counts = Counts()
        tags_of: TagsOf = books.accounts()
        try:
            answer = self._ask(connection, tags_of, links, choices)
        except BankTroubleError as exc:
            connection.kept.problem = exc.problem
            now = datetime.now(UTC)
        else:
            accounts = {f"{prefix}{key}": account for key, account in answer.accounts.items()}
            connection.kept.name = answer.name or connection.kept.name
            source = self._source(connection.id, connection.kept)
            title = f"Sync {source.title}"
            for choice in choices:
                at = accounts.get(choice.reference)
                if at is None or answer.is_incomplete:
                    continue
                if links[choice.reference].account.asks_owed(at.balance, is_signed=at.is_signed):
                    at.problem = at.problem or _SAY_OWED
                if at.problem is None:
                    coming.append(choice)

            def work(draft: Draft, some: Collection[str] = accounts) -> tuple[Counts, TagsOf]:
                taken = {reference: accounts[reference] for reference in some}
                with localcontext(prec=_DIGITS):
                    counts = bring_in(
                        draft,
                        source,
                        taken,
                        starts,
                        since,
                        [choice for choice in coming if choice.reference in some],
                        is_incomplete=answer.is_incomplete,
                    )
                return counts, draft.accounts()

            try:
                # Nobody's own save has to wait for all of a sync.
                counts, tags_of = books.prepare_and_write(title, work)
            except Exception as exc:
                if isinstance(exc, DomainError) and not isinstance(exc, DomainValidationError):
                    raise
                # One account mustn't keep the others from coming in.
                refused = find_refused(books, [ref for ref in starts if ref in accounts], work)
                if not refused:
                    raise
                for reference, reason in refused.items():
                    accounts.pop(reference).problem = reason
                coming = [choice for choice in coming if choice.reference in accounts]
                counts, tags_of = books.prepare_and_write(title, work)
            remember(connection.kept, answer)
            now = datetime.now(UTC)
            for reference, at_bank in accounts.items():
                if at_bank.problem is None and not answer.is_incomplete:
                    connection.kept.accounts[reference.removeprefix(prefix)].synced = now
                    behind.discard(reference)
            if not (answer.is_incomplete and answer.problem and answer.problem.url):
                connection.kept.synced = now
        for choice in choices:
            if choice not in coming:
                # It says why, and stays in the list so that it can be tried again.
                account = connection.kept.accounts[choice.asked.id]
                account.problem = account.problem or connection.kept.problem
                account.is_listed = True
                behind.discard(choice.reference)
        _note(connection, now, counts, left_out=len(behind))
        return counts, tags_of

    def _ask(
        self,
        connection: Connection,
        tags_of: TagsOf,
        links: Mapping[str, Link],
        choices: Sequence[Choice],
    ) -> Answer:
        prefix = self._source(connection.id, connection.kept).prefix
        linked = {tags.get("synced", "") for tags in tags_of.values()}
        known = {ref.removeprefix(prefix) for ref in linked if ref.startswith(prefix)}
        so_far = {ref.removeprefix(prefix): link.progress for ref, link in links.items()}
        asked = Asked(
            name=connection.kept.name,
            starts={key: first_day(how_far) for key, how_far in so_far.items()},
            reached={key: how_far.synced for key, how_far in so_far.items() if how_far.synced},
            new={choice.asked.id for choice in choices},
            shared={key: shared for key in so_far if (shared := how_shared(connection.kept, key))},
            known=known | so_far.keys(),
            unlikely={
                key
                for key, account in connection.kept.accounts.items()
                if account.problem or (key in so_far and account.day == str(so_far[key].synced))
            },
            count_request=lambda needed: connection.count_request(needed=needed),
            note_waiting=lambda: self._waiting.add(connection.id),
        )
        return self._services[connection.kept.provider].fetch(connection.access(), asked)

    def _here(self, books: Books, connection: Connection) -> set[str] | None:
        """Its accounts that a sync updates, or None if the books can't be read."""
        prefix = self._source(connection.id, connection.kept).prefix
        try:
            return _to_sync(books.accounts(), prefix)
        except (DomainError, OSError):
            return None

    def _refuse_taken(self, books: Books, prefix: str, asked: Sequence[BankAccountIn]) -> None:
        """Keep each account with one bank account, and the other way around."""
        said = self.said()
        kept_by = {
            tags["synced"]: name
            for name, tags in books.accounts().items()
            if (known := said.get(tags.get("synced", ""))) and known.is_listed
        }
        for item in asked:
            if name := kept_by.get(f"{prefix}{item.id}"):
                raise ConflictError(f"This account at the bank is here already, as {name}.")
            if item.account in kept_by.values():
                raise ConflictError(f"{item.account} already gets its transactions from a bank.")
        both = [item.id for item in asked], [item.account for item in asked if item.account]
        if any(count > 1 for listed in both for count in Counter(listed).values()):
            raise ConflictError("Each account can only be chosen once.")


def _to_sync(tags_of: TagsOf, prefix: str) -> set[str]:
    """The accounts of a connection that a sync updates, by reference."""
    return {
        reference
        for tags in tags_of.values()
        if (reference := tags.get("synced", "")).startswith(prefix) and "closed" not in tags
    }


def _is_due(kept: Kept, since: datetime) -> bool:
    last = kept.last_sync
    # One in the future was noted while the clock was wrong.
    return kept.wants_sync or last is None or not since <= last.at <= datetime.now(UTC)


def _is_untried(exc: Exception) -> bool:
    """Whether a sync that failed with this can be tried again at once, and nothing is noted."""
    if isinstance(exc, TooManyRequestsError):
        return not exc.was_asked
    return isinstance(exc, (ConflictError, NotFoundError))


def _note(connection: Connection, at: datetime, counts: Counts, *, left_out: int) -> None:
    kept = connection.kept
    # A clock that was ahead would keep these from ever being too long ago.
    known: list[Kept | KeptAccount] = [kept, *kept.accounts.values()]
    for one in known:
        one.synced = min(one.synced, at) if one.synced else None
    kept.wants_sync = False
    kept.last_sync = LastSyncOut(
        at=at,
        added=counts.added,
        moves=counts.moves,
        balances=len(counts.balances),
        left_out=left_out,
    )
    _save_after(connection)


def _save_after(connection: Connection) -> None:
    """Save what's known, after what was asked for is done. It mustn't look as if it wasn't."""
    try:
        connection.save()
    except ServiceUnavailableError as exc:
        kept = connection.kept
        if not (kept.problem and kept.problem.needs):
            kept.problem = Problem(message=str(exc))
        connection.keep_unsaved()


def _refuse_impossible(service: BankService, since: date) -> None:
    today = date.today()
    # Tomorrow has begun in some browsers before it does on the server.
    if since > today + timedelta(days=1):
        raise DomainValidationError("Choose a date that isn't in the future.")
    if since < today - service.furthest:
        first = today - service.furthest
        raise DomainValidationError(f"{service.why_no_further} Choose {first} or later.")


def _choice(connection: Connection, prefix: str, asked: BankAccountIn) -> Choice:
    account = connection.kept.accounts.get(asked.id)
    if account is None or not account.is_listed:
        raise NotFoundError("The bank doesn't have this account. Load the page again.")
    if account.balance is None or not can_be_here(account.asset):
        reason = account.problem.message if account.problem else "It can't be brought in."
        raise DomainValidationError(f"{account.name}: {reason}")
    return Choice(
        asked=asked,
        reference=f"{prefix}{asked.id}",
        name=account.name,
        balance=account.balance,
        is_signed=account.is_signed,
    )
