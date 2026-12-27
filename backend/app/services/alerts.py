"""What every page says about the banks, so that nobody has to look at Banks to notice."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta

from ..schemas import AlertOut
from .bank_shown import TagsOf
from .connections import Kept, KeptAccount, Needs
from .overview import identities

_TOO_LONG = timedelta(days=2)
_TOO_QUIET = timedelta(days=7)
# One step that helps every bank of the connection.
_ASKS_FOR_ALL: dict[Needs, str] = {
    "token": "SimpleFIN needs a new setup token for {banks}.",
    "renewal": "Your SimpleFIN subscription has ended. Renew it to keep syncing {banks}.",
}
_ASKS: dict[Needs, str] = {
    "login": "{bank} needs you to log in again.",
    "reconnecting": "{bank} can't sync any more. Disconnect it, and connect it again.",
}


def alerts_about(
    connection_id: str, prefix: str, kept: Kept, tags_of: TagsOf, *, syncs_soon: bool
) -> Iterator[AlertOut]:
    """What's wrong with the banks of a connection that have accounts in the books."""
    names = [name for name, tags in tags_of.items() if tags.get("synced", "").startswith(prefix)]
    banks: defaultdict[str, dict[str, KeptAccount]] = defaultdict(dict)
    for account in identities(names, tags_of).values():
        key = tags_of[account.id]["synced"].removeprefix(prefix)
        said = kept.accounts.get(key)
        if said and not account.closed:
            banks[said.bank][key] = said
    general = kept.problem.needs if kept.problem else None
    if general in _ASKS_FOR_ALL:
        named = list(banks) or [kept.name]
        if len(named) > 2:
            named = [", ".join(named[:-1]) + ",", named[-1]]
        text = _ASKS_FOR_ALL[general].format(banks=" and ".join(named))
        yield AlertOut(kind="login", text=text, connection=connection_id)
        return
    for bank, here in (banks or {kept.name: {}}).items():
        accounts = list(here.values())
        problems = [kept.problem, *(account.problem for account in accounts)]
        if needs := next((one.needs for one in problems if one and one.needs), None):
            text = _ASKS[needs].format(bank=bank)
            yield AlertOut(kind="login", text=text, connection=connection_id)
        elif syncs_soon:
            continue  # that will tell
        elif text := _stale(bank, kept, accounts) or _quiet(bank, kept, here):
            yield AlertOut(kind="stale", text=text, connection=connection_id)


def _stale(bank: str, kept: Kept, accounts: list[KeptAccount]) -> str:
    """Empty unless something hasn't come for too long, although it was tried."""
    tried = kept.last_sync.at if kept.last_sync else None
    worked = [account.synced for account in accounts] or [kept.synced]
    failing = [at for at in worked if at and tried and at < tried]
    since = datetime.now(UTC) - min(failing, default=datetime.now(UTC))
    if since <= _TOO_LONG:
        return ""
    if len(failing) < len(worked):
        return f"Some accounts at {bank} haven't synced for {since.days} days."
    return f"{bank} hasn't synced for {since.days} days."


def _quiet(bank: str, kept: Kept, here: Mapping[str, KeptAccount]) -> str:
    """Empty unless one of its logins had sent nothing for too long when a sync last asked.

    That's not about now, because the app may have been off since. One account alone can be quiet,
    so all that the login has count, also those that aren't in the books.
    """
    now = datetime.now(UTC)
    quiet: list[date] = []
    for login in {_login_of(key) for key in here}:
        days = [at.day for key, at in kept.accounts.items() if _login_of(key) == login and at.day]
        asked = [at.synced for key, at in here.items() if _login_of(key) == login and at.synced]
        if days and asked:
            heard = date.fromisoformat(max(days))
            # The clock may have been ahead when it asked.
            if min(max(asked), now).astimezone().date() - heard >= _TOO_QUIET:
                quiet.append(heard)
    if not quiet:
        return ""
    since = min(quiet)
    year = "" if since.year == now.astimezone().year else f", {since.year}"
    return f"{bank} hasn't sent anything since {since:%b} {since.day}{year}."


def _login_of(key: str) -> str:
    """SimpleFIN names it before the account. At Plaid, a connection is one login."""
    return key.rpartition(":")[0]
