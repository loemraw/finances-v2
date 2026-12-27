"""Asking Plaid: its page for connecting a bank, the access that comes out, and what a bank says.

Everything special about Plaid is here and in plaid_answers. Each request holds the app's keys, and
most hold the access to a bank or something that can be exchanged for one, so none of them may end
up in a message or a log.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from time import monotonic, sleep
from typing import Final
from urllib.parse import urlsplit

from ..config import Settings
from ..crypto import SecretConfigurationError, read_secret_file
from ..schemas import Kind
from .bank_answers import Answer
from .bank_books import DAYS_TO_REPLACE, Source
from .bank_http import NOT_READ, Json, dicts, not_understood, read_json, request, text, without
from .bank_service import Asked, BankTroubleError
from .bank_text import one_line
from .connections import Problem, Shared
from .errors import (
    ConflictError,
    DomainError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UpstreamProviderError,
)
from .plaid_answers import (
    WHO,
    add_holdings,
    add_transactions,
    last_heard,
    last_update,
    read_accounts,
    read_moment,
)

_PRODUCTION = "production.plaid.com"
_FURTHEST = timedelta(days=730)
# Some banks are ahead by some days.
_AHEAD = timedelta(days=7)
_MOST_IN_A_PAGE = 500
_MOST_TRIES = 5
# How long to wait before asking again whether a bank has sent its history.
# Plaid allows 15 of some requests a minute.
_PAUSE = 5
# What Plaid first gets of an account's history, and then the rest at once. It's 30 days.
_FIRST_PART = timedelta(days=35)
# Usually all of it is there within a minute.
_A_WHILE = timedelta(hours=1)
_MOST_IN_A_MESSAGE = 500
# What an access and the other secrets look like, for one that isn't known here.
_SECRET_RE = re.compile(r"(access|public|link|processor)-(sandbox|development|production)-[\w-]+")

_NOT_READY = "PRODUCT_NOT_READY"
_COMPLETE = "HISTORICAL_UPDATE_COMPLETE"
_NO_HISTORY_YET = Problem(
    message="Your bank is still sending its history. Try again in a few minutes."
)
_NO_HISTORY = Problem(
    message="Plaid hasn't got this account's history from your bank. Try again later, or bring in "
    "transactions since today to go on without it."
)
_NOTHING_NEW_YET = Problem(
    message="Plaid hasn't got this account's history from your bank yet. Sync again later."
)

_WANTS_LOGIN = {
    "ITEM_LOGIN_REQUIRED",
    "ACCESS_NOT_GRANTED",
    "INVALID_CREDENTIALS",
    "INVALID_UPDATED_USERNAME",
    "MANUAL_VERIFICATION_REQUIRED",
    "INSUFFICIENT_CREDENTIALS",
}
# How Plaid says that nobody has agreed to show the investments.
_NO_CONSENT = {"ADDITIONAL_CONSENT_REQUIRED", "ACCESS_NOT_GRANTED", "NO_INVESTMENT_ACCOUNTS"}
_WANTS_SOMETHING = {"ITEM_LOCKED", "PASSWORD_RESET_REQUIRED", "USER_SETUP_REQUIRED"}
_ENDED = {
    "ITEM_NOT_FOUND",
    "NO_ACCOUNTS",
    "ITEM_NOT_SUPPORTED",
    "USER_PERMISSION_REVOKED",
    "INSTITUTION_NO_LONGER_SUPPORTED",
}
_WRONG_KEYS = {"INVALID_API_KEYS", "UNAUTHORIZED_ENVIRONMENT"}
_LINK_IS_OVER = {"INVALID_LINK_TOKEN", "INVALID_PUBLIC_TOKEN"}


class PlaidError(DomainError):
    """Plaid refused a request. The message is fit to be shown."""

    def __init__(self, kind: str, code: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code


class LinkOverError(DomainError):
    """Plaid's page can't lead to anything any more."""


@dataclass(frozen=True)
class Link:
    """Plaid's page for connecting a bank."""

    token: str = field(repr=False)
    url: str
    expires: datetime


@dataclass(frozen=True)
class Connected:
    """A bank that someone connected there."""

    public_token: str = field(repr=False)
    bank: str


@dataclass(frozen=True)
class Visits:
    """What people did at Plaid's page so far. It can be opened more than once."""

    connected: Sequence[Connected]
    started: datetime | None  # the first visit
    given_up: int  # how many visits ended without anything
    is_given_up: bool  # the last one did
    is_through: bool  # one of them got through to the bank


@dataclass(frozen=True)
class NewAccess:
    access: str = field(repr=False)
    item: str  # what Plaid calls the connection


class Plaid:
    """The service, as `BankService` describes it, and what comes before: Plaid's page."""

    provider: Final = "plaid"
    furthest = _FURTHEST
    why_no_further = f"Plaid has at most {_FURTHEST.days} days of history."

    def __init__(self, settings: Settings) -> None:
        self._base_url = settings.plaid_base_url.rstrip("/")
        self._client_id_file = settings.plaid_client_id_file
        self._secret_file = settings.plaid_secret_file
        self._most_seconds = settings.plaid_history_wait_seconds
        self._quiet = timedelta(seconds=settings.plaid_history_quiet_seconds)

    @property
    def is_ready(self) -> bool:
        try:
            self._keys()
        except ServiceUnavailableError:
            return False
        return True

    @property
    def is_sandbox(self) -> bool:
        return urlsplit(self._base_url).hostname != _PRODUCTION

    def source(self, connection_id: str, name: str) -> Source:
        return Source(prefix=f"plaid/{connection_id}/", title=name, changes_ids=True)

    # Plaid's page

    def new_link(self) -> Link:
        """For another bank."""
        return self._link(
            {
                "products": ["transactions"],
                # Asked for later, only if there's an investment account, because it may cost more.
                "additional_consented_products": ["investments"],
                "transactions": {"days_requested": _FURTHEST.days},
            }
        )

    def link_again(self, access: str, *, choose_accounts: bool) -> Link:
        """For logging in again, or else for choosing what the bank shares."""
        if not choose_accounts:
            return self._link({"access_token": access})
        choosing = {"access_token": access, "update": {"account_selection_enabled": True}}
        return self._link({**choosing, "additional_consented_products": ["investments"]}, choosing)

    def _link(self, options: Json, otherwise: Json | None = None) -> Link:
        """`otherwise` is for a bank that doesn't have what the options ask for."""
        body = {
            "client_name": "Finances",
            "language": "en",
            "country_codes": ["US"],
            "user": {"client_user_id": "owner"},
            "hosted_link": {},
        }
        try:
            try:
                answer = self._ask("/link/token/create", {**body, **options})
            except PlaidError as exc:
                if exc.code != "INVALID_FIELD" or otherwise is None:
                    raise
                answer = self._ask("/link/token/create", {**body, **otherwise})
        except PlaidError as exc:
            if problem := _problem(exc, "Your bank"):
                raise ConflictError(problem.message) from None
            raise _failure(exc) from None
        token, url = text(answer, "link_token"), text(answer, "hosted_link_url")
        if not token or urlsplit(url).scheme != "https":
            raise not_understood(WHO)
        try:
            expires = datetime.fromisoformat(answer["expiration"]).astimezone(UTC)
        except NOT_READ:
            raise not_understood(WHO) from None
        return Link(token=token, url=url, expires=expires)

    def visits(self, token: str) -> Visits:
        try:
            answer = self._ask("/link/token/get", {"link_token": token})
        except PlaidError as exc:
            if exc.code in _LINK_IS_OVER:
                raise LinkOverError(str(exc)) from None
            raise _failure(exc) from None
        sessions = sorted(
            dicts(WHO, answer, "link_sessions"), key=lambda session: text(session, "started_at")
        )
        given_up = [bool(session.get("exit")) for session in sessions]
        return Visits(
            connected=[bank for session in sessions for bank in _connected(session)],
            started=_started(sessions[0]) if sessions else None,
            given_up=sum(given_up),
            is_given_up=bool(given_up) and given_up[-1],
            is_through=any(map(_is_through, sessions)),
        )

    def exchange(self, public_token: str) -> NewAccess:
        try:
            answer = self._ask("/item/public_token/exchange", {"public_token": public_token})
        except PlaidError as exc:
            if exc.code in _LINK_IS_OVER:
                raise LinkOverError(str(exc)) from None
            raise _failure(exc) from None
        access, item = text(answer, "access_token"), text(answer, "item_id")
        if not access:
            raise not_understood(WHO)
        return NewAccess(access=access, item=item)

    # A connection

    def end(self, access: Callable[[], str]) -> str | None:
        try:
            self._ask("/item/remove", {"access_token": access()})
        except PlaidError as exc:
            if exc.code == "INVALID_ACCESS_TOKEN":
                # With the keys of now there's nothing to end, and the ones of then may be gone.
                return (
                    "It was connected with other Plaid keys, so Plaid couldn't be told, and may "
                    "still count it."
                )
            if exc.code != "ITEM_NOT_FOUND":  # it has ended already
                raise _failure(exc) from None
        return None

    def fetch(self, access: str, asked: Asked) -> Answer:
        name = asked.name
        until = monotonic() + (self._most_seconds if asked.new else 0)

        def wait() -> bool:
            """Wait a little for the bank. False if it's too late for that."""
            left = until - monotonic()
            if left <= 0:
                return False
            asked.note_waiting()
            sleep(min(left, _PAUSE))
            return True

        def ask(path: str, **options: object) -> Json:
            while True:
                try:
                    return self._ask(path, {"access_token": access, **options})
                except PlaidError as exc:
                    if exc.code != _NOT_READY or not wait():
                        raise

        try:
            lacking, complete = self._lacking_history(ask, asked, wait)
            starts = [start for key, start in asked.starts.items() if key not in lacking]
            about = ask("/item/get")
            item = about.get("item")
            if isinstance(item, dict):
                name = one_line(text(item, "institution_name")) or name
            if starts:
                answer, transactions = self._transactions(ask, min(starts) - DAYS_TO_REPLACE)
            else:
                answer, transactions = ask("/accounts/get"), []
            heard = last_heard(about, "transactions")
            accounts, unreadable = read_accounts(answer, name, heard)
            for key in lacking.keys() & accounts.keys():
                accounts[key].problem = accounts[key].problem or lacking[key]
            add_transactions(accounts, transactions)
        except PlaidError as exc:
            if problem := _problem(exc, name):
                raise BankTroubleError(problem) from None
            raise _failure(exc) from None

        investments = {
            key: account
            for key, account in accounts.items()
            if key in asked.starts and account.kind is Kind.INVESTMENTS and account.problem is None
        }
        # What's about all of them is about the bank.
        is_same = all(reason == _NO_HISTORY_YET for reason in lacking.values())
        problem = _NO_HISTORY_YET if lacking and not starts and is_same else None
        if investments:
            try:
                add_holdings(investments, ask("/investments/holdings/get"))
            except PlaidError as exc:
                # The other accounts don't need this.
                no_consent = Problem(
                    message=f"{name} doesn't let the app see your investments. Use “Choose "
                    "accounts at the bank” to allow it."
                )
                reason = no_consent if exc.code in _NO_CONSENT else _problem(exc, name)
                if reason is None:
                    raise _failure(exc) from None
                problem = reason if reason.needs_login else problem
                for account in investments.values():
                    account.problem = reason
            for account in investments.values():
                account.day = last_heard(about, "investments") or account.day

        gone = Problem(message=f"{name} doesn't list this account any more.")
        listed = accounts.keys() | unreadable.keys()
        return Answer(
            name=name,
            accounts=accounts,
            unreadable=unreadable,
            missing=dict.fromkeys(asked.known - listed, gone),
            problem=problem,
            is_incomplete=False,
            complete=complete,
        )

    def _lacking_history(
        self, ask: Callable[..., Json], asked: Asked, wait: Callable[[], bool]
    ) -> tuple[dict[str, Problem], set[str]]:
        """The accounts in `starts` that Plaid doesn't have everything of yet, and what to say.

        And those in `shared` that it has everything of, as it turned out.
        """
        if not asked.starts:
            return {}, set()
        if not self._has_all_history(ask, wait):
            return dict.fromkeys(asked.starts, _NO_HISTORY_YET), set()
        # That's about the bank as it was when it was connected. What someone shares later is
        # listed before its history is there.
        waiting = {
            key: shared
            for key, shared in asked.shared.items()
            if key in asked.starts and asked.starts[key] < shared.found.astimezone().date()
        }
        if waiting:
            listed, _ = read_accounts(ask("/accounts/get"), asked.name, None)
            waiting = {
                key: shared
                for key, shared in waiting.items()
                # There's nothing but the holdings of investments, which don't come from there.
                if key in listed and listed[key].kind is not Kind.INVESTMENTS
            }
        complete: set[str] = set()
        problems: dict[str, Problem] = {}
        while waiting:
            now, heard = datetime.now(UTC), last_update(ask("/item/get"), "transactions")
            complete |= _with_older_transactions(ask, waiting)
            problems = {}
            for key, shared in waiting.items():
                if heard and heard > shared.began:
                    if now - max(heard, shared.found) >= self._quiet:
                        complete.add(key)
                    problems[key] = _NO_HISTORY_YET
                elif now - shared.began < _A_WHILE:
                    problems[key] = _NO_HISTORY_YET
                else:
                    problems[key] = _NO_HISTORY if key in asked.new else _NOTHING_NEW_YET
            waiting = {key: shared for key, shared in waiting.items() if key not in complete}
            if not waiting or not wait():
                break
        return {key: problems[key] for key in waiting}, complete

    def _has_all_history(self, ask: Callable[..., Json], wait: Callable[[], bool]) -> bool:
        """`/transactions/get` doesn't say when it has only a part. Only this one does."""
        while True:
            try:
                answer = ask("/transactions/sync", count=1)
            except PlaidError as exc:
                if exc.code == _NOT_READY:
                    return False
                raise
            if text(answer, "transactions_update_status") == _COMPLETE:
                return True
            if not wait():
                return False

    def _transactions(self, ask: Callable[..., Json], since: date) -> tuple[Json, list[Json]]:
        """One page after the other, all of them from the same state of things."""
        for _ in range(_MOST_TRIES):
            found: dict[str, Json] = {}
            total = None
            while total is None or len(found) < total:
                answer = ask(
                    "/transactions/get",
                    start_date=str(since),
                    end_date=str(date.today() + _AHEAD),
                    options={
                        "count": _MOST_IN_A_PAGE,
                        "offset": len(found),
                        "include_original_description": True,
                    },
                )
                page = dicts(WHO, answer, "transactions")
                before = len(found)
                found |= {text(item, "transaction_id"): item for item in page}
                is_same = total in (None, answer.get("total_transactions"))
                total = answer.get("total_transactions")
                if not isinstance(total, int):
                    raise not_understood(WHO)
                if not is_same or len(found) != before + len(page) or (not page and total > before):
                    break  # it changed in between
            else:
                return answer, list(found.values())
        raise UpstreamProviderError(
            "The transactions at Plaid kept changing, so nothing was changed here. Try again later."
        )

    # The way there

    def _keys(self) -> tuple[str, str]:
        try:
            return (
                read_secret_file(self._client_id_file, name="PLAID_CLIENT_ID_FILE"),
                read_secret_file(self._secret_file, name="PLAID_SECRET_FILE"),
            )
        except (SecretConfigurationError, OSError, UnicodeError):
            raise ServiceUnavailableError(
                "To use Plaid, this app needs your keys. Set PLAID_CLIENT_ID_FILE and "
                "PLAID_SECRET_FILE."
            ) from None

    def _ask(self, path: str, body: Json) -> Json:
        """Raises `PlaidError` if Plaid refuses."""
        client_id, secret = self._keys()
        status, said = request(
            WHO,
            "POST",
            f"{self._base_url}{path}",
            body={**body, "client_id": client_id, "secret": secret},
        )
        if status == 200:
            return read_json(WHO, said)
        try:
            answer = read_json(WHO, said)
        except UpstreamProviderError:
            answer = {}
        tokens = [str(value) for key, value in body.items() if key.endswith("_token")]
        message = text(answer, "display_message") or text(answer, "error_message")
        message = _SECRET_RE.sub("…", without([client_id, secret, *tokens], message))
        raise PlaidError(
            kind="RATE_LIMIT_EXCEEDED" if status == 429 else text(answer, "error_type"),
            code=text(answer, "error_code"),
            message=one_line(message)[:_MOST_IN_A_MESSAGE] or f"HTTP {status}",
        )


def _with_older_transactions(ask: Callable[..., Json], shared: Mapping[str, Shared]) -> set[str]:
    """Those that have more than the first part. The rest came together with it."""
    ends = {key: how.began.date() - _FIRST_PART for key, how in shared.items()}
    long_ago = date.today() - _FURTHEST
    first, last = min(how.gone or long_ago for how in shared.values()), max(ends.values())
    if first > last:
        return set()
    answer = ask(
        "/transactions/get",
        start_date=str(first),
        end_date=str(last),
        options={"account_ids": sorted(shared), "count": _MOST_IN_A_PAGE},
    )
    found = [
        (text(item, "account_id"), text(item, "date"))
        for item in dicts(WHO, answer, "transactions")
    ]
    return {
        key
        for key, day in found
        if key in shared and str(shared[key].gone or "") < day <= str(ends[key])
    }


def _started(session: Json) -> datetime | None:
    try:
        return read_moment(session["started_at"])
    except NOT_READ:
        return None


def _is_through(session: Json) -> bool:
    """Whether Plaid's page has said that it worked.

    It then asks for a phone number, and the visit only ends after that. By then the bank is
    connected already, so many close the page there.
    """
    seen = {
        text(metadata, "view_name")
        for event in dicts(WHO, session, "events")
        if isinstance(metadata := event.get("event_metadata"), dict)
    }
    return "CONNECTED" in seen or bool(session.get("finished_at") and not session.get("exit"))


def _connected(session: Json) -> Iterator[Connected]:
    results = session.get("results")
    for result in dicts(WHO, results, "item_add_results") if isinstance(results, dict) else []:
        bank = result.get("institution")
        name = one_line(text(bank, "name")) if isinstance(bank, dict) else ""
        if token := text(result, "public_token"):
            yield Connected(public_token=token, bank=name or "Your bank")


def _problem(exc: PlaidError, bank: str) -> Problem | None:
    """What's wrong with the login or the bank. None if it's about something else."""
    if exc.code in _WANTS_LOGIN:
        return Problem(message=f"{bank} wants you to log in again.", needs="login")
    if exc.code in _WANTS_SOMETHING:
        message = (
            f"{bank} wants you to sort something out on its own site first. Then log in again here."
        )
        return Problem(message=message, needs="login")
    if exc.code in _ENDED:
        return Problem(
            message="Plaid can't reach this bank for you any more. Disconnect it, and connect it "
            "again.",
            needs="reconnecting",
        )
    if exc.kind == "INSTITUTION_ERROR":
        return Problem(message=f"{bank} isn't answering Plaid right now. Sync again later.")
    if exc.code == _NOT_READY:
        return _NO_HISTORY_YET
    return Problem(message=str(exc)) if exc.kind == "ITEM_ERROR" else None


def _failure(exc: PlaidError) -> DomainError:
    """What went wrong if it's not about a login or a bank."""
    if exc.kind == "RATE_LIMIT_EXCEEDED":
        return TooManyRequestsError(
            "Plaid asks to wait.",
            works_again=datetime.now(UTC) + timedelta(minutes=1),
            was_asked=True,
        )
    # Plaid says it differently if they don't even look like keys.
    is_malformed = exc.code == "INVALID_FIELD" and str(exc).startswith(("client_id ", "secret "))
    if exc.code in _WRONG_KEYS or is_malformed:
        return ServiceUnavailableError(
            "Plaid doesn't accept the app's keys. Look at PLAID_CLIENT_ID_FILE, PLAID_SECRET_FILE "
            "and PLAID_BASE_URL."
        )
    if exc.code == "INVALID_ACCESS_TOKEN":
        return ServiceUnavailableError(
            "Plaid doesn't know this connection with the app's keys. Check them, or disconnect it."
        )
    return UpstreamProviderError(f"Plaid couldn't do that, so nothing was changed. It says: {exc}")
