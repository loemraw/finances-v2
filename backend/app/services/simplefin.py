"""Asking SimpleFIN: exchanging a setup token, and reading accounts and transactions.

Everything special about SimpleFIN is here. An access address holds a name and a password, and a
setup token can be exchanged for one, so neither may end up in a message or a log.
"""

from __future__ import annotations

import base64
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit

from ..money import canonicalize_quantity
from .bank_answers import (
    Answer,
    BankAccount,
    BankHolding,
    BankTransaction,
    UnfitError,
    UnreadableAccount,
    can_be_here,
    refuse_other_currency,
)
from .bank_books import Source
from .bank_http import NOT_READ, Json, dicts, not_understood, read_json, request, text, without
from .bank_service import Asked, BankTroubleError
from .bank_text import one_line
from .connections import Problem
from .errors import ConflictError, DomainValidationError, UpstreamProviderError

_WHO = "SimpleFIN"
_MOST_IN_A_MESSAGE = 500
# SimpleFIN complains about more than 45 days in one request. The newest one has no end, and
# SimpleFIN looks a little ahead then, so it starts later.
_STEP = timedelta(days=45)
_NEWEST_STEP = timedelta(days=40)


@dataclass(frozen=True)
class _Access:
    address: str = field(repr=False)
    user: str = field(repr=False)
    password: str = field(repr=False)
    site: str  # where a person can fix something

    def without_secrets(self, said: str) -> str:
        login = (
            base64.b64encode(f"{self.user}:{self.password}".encode("utf-8", "surrogateescape"))
            .decode()
            .rstrip("=")
        )
        # The demo's user is called "demo", which is a word that messages may have.
        secrets = [login, self.password, *([self.user] if len(self.user) >= 8 else [])]
        return without(secrets, said)


def account_id(bank: str, account: str) -> str:
    """SimpleFIN's ids for a bank and for an account there as one, which fits in a tag."""
    return f"{quote(bank, safe='')}:{quote(account, safe='')}"


class SimpleFin:
    """The service, as `BankService` describes it, and what comes before: the setup token."""

    provider: Final = "simplefin"
    # As far back as the requests of a day reach, with some left for the syncs by themselves.
    furthest = _NEWEST_STEP + 16 * _STEP
    why_no_further = "That's further back than SimpleFIN can be asked in a day."

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url

    def source(self, connection_id: str, name: str) -> Source:
        return Source(prefix=f"simplefin/{connection_id}/", title="SimpleFIN", changes_ids=False)

    def end(self, access: Callable[[], str]) -> str | None:
        """Only its owner can end it, at SimpleFIN."""
        return None

    def claim_address(self, token: str) -> str:
        """The address in a setup token, however it was pasted."""
        wrong = DomainValidationError(
            "That isn't a SimpleFIN setup token. Copy all of it, exactly as SimpleFIN shows it."
        )
        packed = "".join(token.split()).rstrip("=").replace("-", "+").replace("_", "/")
        try:
            padded = packed + "=" * (-len(packed) % 4)
            address = base64.b64decode(padded, validate=True).decode("ascii").strip()
            parts = urlsplit(address)
            _ = parts.port  # raises if it can't be one
            is_address = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            raise wrong from None
        if not is_address:
            raise wrong
        if not _is_allowed(address, self._base_url):
            raise DomainValidationError(
                "That setup token leads to an address that isn't secure (https), so the app "
                "doesn't use it."
            )
        return address

    def claim(self, address: str) -> str:
        """Exchange a setup token for an access address. It works once."""
        try:
            status, body = request(_WHO, "POST", address)
        except UpstreamProviderError:
            raise UpstreamProviderError(
                "SimpleFIN didn't answer. Try again, and if it refuses this setup token then, get "
                "a new one."
            ) from None
        if 400 <= status < 500 and status not in (408, 429):
            raise ConflictError(
                "SimpleFIN refused this setup token: it was used already, or it's wrong. If you "
                "didn't use it, disable it at SimpleFIN, because someone else may have. Then get a "
                "new one."
            )
        if status != 200:
            raise UpstreamProviderError(
                f"SimpleFIN couldn't exchange the setup token (HTTP {status}). Try again later."
            )
        access = body.decode("utf-8", errors="replace").strip()
        _parse_access(access, self._base_url)
        return access

    def fetch(self, access: str, asked: Asked) -> Answer:
        starts, known = asked.starts, asked.known
        door = _parse_access(access, self._base_url)
        today = date.today()
        errors: list[Json] = []

        def ask(params: Mapping[str, int], *, needed: int = 1) -> Json:
            asked.count_request(needed)
            answer = _ask(door, params)
            errors.extend(filter(_is_for_people, dicts(_WHO, answer, "errlist")))
            return answer

        # The newest step also gets what's older than it needs. Yesterday is in it at least, because
        # an account may start tomorrow.
        newest = max(min(starts.values(), default=today), today - _NEWEST_STEP)
        newest = min(newest, today - timedelta(days=1))

        def older_steps(without: Collection[str]) -> list[tuple[date, date]]:
            first = min((day for key, day in starts.items() if key not in without), default=newest)
            first = max(first, today - self.furthest)
            steps: list[tuple[date, date]] = []
            end = newest
            while end > first:
                steps.append((max(end - _STEP, first), end))
                end = steps[-1][0]
            return steps

        if starts:
            # If the requests won't reach, it's better not to spend the first one either.
            needed = 1 + len(older_steps(asked.unlikely))
            answer = ask({"start-date": _epoch(newest)}, needed=needed)
        else:
            answer = ask({"balances-only": 1})
        banks = {text(bank, "conn_id"): bank for bank in dicts(_WHO, answer, "connections")}
        accounts, unreadable = _read_accounts(answer, banks)
        listed = accounts.keys() | unreadable.keys()
        concerned = {*listed, *known}

        # An account with a problem waits until that's solved, so nothing more is asked for it. And
        # there's nothing more yet if the bank hasn't said anything since the last time.
        problems = _assign(errors, concerned, door)[0]
        behind = {key for key, account in accounts.items() if asked.is_behind(key, account.day)}
        steps = older_steps({*problems, *behind, *(starts.keys() - accounts.keys())})
        for number, (since, until) in enumerate(steps):
            older = ask(
                {"start-date": _epoch(since), "end-date": _epoch(until)}, needed=len(steps) - number
            )
            _add_older(accounts, _read_accounts(older, banks)[0])

        problems, general = _assign(errors, concerned, door)
        for key, account in accounts.items():
            if can_be_here(account.asset):
                account.problem = problems.get(key) or account.problem
        gone = Problem(message="SimpleFIN doesn't list this account any more.")
        names = [_bank_name(bank) for bank in banks.values()]
        return Answer(
            name=", ".join(dict.fromkeys(filter(None, names))),
            accounts=accounts,
            unreadable={
                key: replace(account, problem=problems.get(key, account.problem))
                for key, account in unreadable.items()
            },
            missing={key: problems.get(key, gone) for key in known if key not in listed},
            problem=general,
            is_incomplete=any(_is_about_all(error) for error in errors),
        )


# What SimpleFIN says


def _read_accounts(
    answer: Json, banks: Mapping[str, Json]
) -> tuple[dict[str, BankAccount], dict[str, UnreadableAccount]]:
    """The accounts, and those for which there's not even a balance to read."""
    found: dict[str, BankAccount] = {}
    unreadable: dict[str, UnreadableAccount] = {}
    nonsense = Problem(
        message="SimpleFIN says something about this account that the app can't read."
    )
    for item in dicts(_WHO, answer, "accounts"):
        bank = text(item, "conn_id")
        bank_name = _bank_name(banks.get(bank, {})) or text(item, "conn_name") or "SimpleFIN"
        name = one_line(text(item, "name")) or "Account"
        try:
            key = account_id(bank, _id(item))
        except ValueError:
            raise not_understood(_WHO) from None
        currency = text(item, "currency")
        asset = currency if "://" in currency else currency.upper()
        problem = None
        if not can_be_here(asset):
            message = f"The app can't keep an account in this currency: {one_line(currency)}"
            problem = Problem(message=message)
        try:
            balance = _number(item, "balance")
            day = min(_day(item["balance-date"]), date.today())
        except NOT_READ:
            unreadable[key] = UnreadableAccount(name, bank_name, asset, problem or nonsense)
            continue
        account = found[key] = BankAccount(
            name, bank_name, asset, balance, day, heard=day, problem=problem
        )
        if problem:
            continue
        try:
            account.holdings = _read_holdings(item, asset)
            transactions = map(_read_transaction, dicts(_WHO, item, "transactions"))
            account.transactions = {t.id: t for t in transactions if t is not None}
        except UnfitError as exc:
            account.problem = Problem(message=str(exc))
        except (*NOT_READ, UpstreamProviderError):
            account.problem = nonsense
    return found, unreadable


def _add_older(accounts: dict[str, BankAccount], older: Mapping[str, BankAccount]) -> None:
    left_out = Problem(
        message="SimpleFIN left this account out of a part of its answer. Try again later."
    )
    for key, account in accounts.items():
        if account.problem is None:
            account.problem = older[key].problem if key in older else left_out
        # If something is missing, none of it comes in.
        account.transactions = (
            {} if account.problem else older[key].transactions | account.transactions
        )


def _read_transaction(item: Json) -> BankTransaction | None:
    """None for one that hasn't posted yet."""
    if item.get("pending") or not item["posted"]:
        return None
    posted = _day(item["posted"])
    happened = _day(item["transacted_at"]) if item.get("transacted_at") else posted
    return BankTransaction(
        id=_id(item),
        day=min(happened, date.today()),
        # A bank that doesn't know may also say that it happened when it posted.
        is_day_known=item.get("transacted_at") not in (None, 0, "", item["posted"]),
        posted=posted,
        amount=_number(item, "amount"),
        payee=text(item, "payee"),
        description=text(item, "description"),
        memo=text(item, "memo"),
    )


def _read_holdings(item: Json, currency: str) -> list[BankHolding]:
    holdings = []
    for held in dicts(_WHO, item, "holdings"):
        shares = _number(held, "shares", missing="0")
        symbol, name = text(held, "symbol"), text(held, "description")
        # Cash is what's left of the balance. Some banks list it here as well.
        if not shares or symbol.upper() == currency:
            continue
        if not (symbol or name):
            raise UnfitError("SimpleFIN lists something in this account without its name.")
        called = one_line(symbol or name)
        given = text(held, "currency") or currency
        refuse_other_currency(_WHO, called, given.upper(), currency)
        try:
            value = _number(held, "market_value")
        except ValueError:
            raise UnfitError(f"SimpleFIN doesn't say what {called} is worth.") from None
        holdings.append(BankHolding(symbol=symbol, name=name, shares=shares, value=value))
    return holdings


def _bank_name(bank: Json) -> str:
    return one_line(text(bank, "name") or text(bank, "org_name"))


def _day(timestamp: Any) -> date:
    """The day of a moment. Banks that only know the day give midnight or noon in UTC."""
    moment = datetime.fromtimestamp(int(timestamp), UTC)
    if (moment.hour, moment.minute, moment.second) in ((0, 0, 0), (12, 0, 0)):
        return moment.date()
    return moment.astimezone().date()


def _epoch(day: date) -> int:
    """The start of a day, as early as that is anywhere."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) - 14 * 60 * 60


def _number(item: Json, key: str, *, missing: str | None = None) -> Decimal:
    given = item.get(key)
    if given in (None, "") and missing is not None:
        given = missing
    number = str(given).strip()
    canonicalize_quantity(number)  # raises for nonsense, and for more digits than the app keeps
    return Decimal(number)


def _id(item: Json) -> str:
    """Without one, there's no telling what's new."""
    if not (found := text(item, "id")):
        raise ValueError
    return found


# Problems


def _is_for_people(error: Json) -> bool:
    return not str(error.get("code")).startswith("gen.api")


def _is_about_all(error: Json) -> bool:
    return not error.get("conn_id") and not error.get("account_id")


def _assign(
    errors: Iterable[Json], accounts: Collection[str], door: _Access
) -> tuple[dict[str, Problem], Problem | None]:
    """Each error at the accounts it's about, or else at the connection."""
    about: defaultdict[str, list[Json]] = defaultdict(list)
    general = []
    for error in errors:
        bank, account = (error.get(key) for key in ("conn_id", "account_id"))
        concerned: list[str] = []
        if bank is not None or account is not None:
            for key in accounts:
                of_bank, _, of_account = key.partition(":")
                if (bank is None or quote(str(bank), safe="") == of_bank) and (
                    account is None or quote(str(account), safe="") == of_account
                ):
                    concerned.append(key)
        for key in concerned:
            about[key].append(error)
        if not concerned:
            general.append(error)
    problems = {key: _problem(found, door) for key, found in about.items()}
    problem = _problem(general, door) if general else None
    if problem and not any(map(_is_about_all, general)):
        problem.needs = None  # it's about a bank without any account, so the others are fine
    return problems, problem


def _problem(errors: Iterable[Json], door: _Access) -> Problem:
    errors = list(errors)
    messages = [one_line(door.without_secrets(text(error, "msg"))) for error in errors]
    texts = dict.fromkeys(message or "SimpleFIN reports a problem." for message in messages)
    needs_login = any(str(error.get("code")).endswith(".auth") for error in errors)
    return Problem(
        message=" ".join(texts)[:_MOST_IN_A_MESSAGE],
        url=door.site if needs_login else None,
        needs="login" if needs_login else None,
    )


# The way there


def _is_allowed(address: str, base_url: str) -> bool:
    """Only addresses with a certificate, and the one the app was set up with."""
    parts, base = urlsplit(address), urlsplit(base_url)
    is_ours = (parts.scheme, parts.hostname, parts.port) == (base.scheme, base.hostname, base.port)
    return parts.scheme == "https" or is_ours


def _parse_access(access: str, base_url: str) -> _Access:
    try:
        parts = urlsplit(access)
        host, port = parts.hostname, parts.port
        is_right = bool(host and parts.username and parts.password is not None)
        is_right = is_right and _is_allowed(access, base_url) and not re.search(r"\s", access)
    except ValueError:
        is_right = False
    if not is_right:
        raise UpstreamProviderError(
            "SimpleFIN answered with something that isn't a secure access address."
        )
    place = f"[{host}]" if host and ":" in host else host
    site = f"{parts.scheme}://{place}{f':{port}' if port else ''}"
    return _Access(
        address=f"{site}{parts.path.rstrip('/')}",
        user=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        site=f"{site}/",
    )


def _ask(door: _Access, params: Mapping[str, int]) -> Json:
    status, body = request(
        _WHO,
        "GET",
        f"{door.address}/accounts",
        params={"version": 2, **params},
        auth=(door.user, door.password),
    )
    if status in (401, 403):
        raise BankTroubleError(
            Problem(
                message="SimpleFIN doesn't accept this connection any more. Get a new setup "
                "token there, and use it here.",
                url=door.site,
                needs="token",
            )
        )
    if status == 402:
        raise BankTroubleError(
            Problem(
                message="Your SimpleFIN subscription has ended. Renew it there.",
                url=door.site,
                needs="renewal",
            )
        )
    if status != 200:
        raise UpstreamProviderError(
            f"SimpleFIN couldn't answer (HTTP {status}), so nothing was changed. Try again later."
        )
    answer = read_json(_WHO, body)
    if not all(isinstance(answer.get(key), list) for key in ("accounts", "connections")):
        raise not_understood(_WHO)
    return answer
