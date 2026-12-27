"""What every page says about the banks, so that nobody has to look at Banks to notice."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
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
    banks: defaultdict[str, list[KeptAccount]] = defaultdict(list)
    for account in identities(names, tags_of).values():
        said = kept.accounts.get(tags_of[account.id]["synced"].removeprefix(prefix))
        if said and not account.closed:
            banks[said.bank].append(said)
    general = kept.problem.needs if kept.problem else None
    if general in _ASKS_FOR_ALL:
        named = list(banks) or [kept.name]
        if len(named) > 2:
            named = [", ".join(named[:-1]) + ",", named[-1]]
        text = _ASKS_FOR_ALL[general].format(banks=" and ".join(named))
        yield AlertOut(kind="login", text=text, connection=connection_id)
        return
    for bank, accounts in (banks or {kept.name: []}).items():
        problems = [kept.problem, *(account.problem for account in accounts)]
        if needs := next((one.needs for one in problems if one and one.needs), None):
            text = _ASKS[needs].format(bank=bank)
            yield AlertOut(kind="login", text=text, connection=connection_id)
        elif syncs_soon:
            continue  # that will tell
        elif text := _stale(bank, kept, accounts) or _quiet(bank, accounts):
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


def _quiet(bank: str, accounts: list[KeptAccount]) -> str:
    """Empty unless it had sent nothing for too long when a sync last asked it.

    That's not about now, because the app may have been off since. One account alone can be quiet.
    """
    heard = max((date.fromisoformat(at.day) for at in accounts if at.day), default=None)
    asked = max((account.synced for account in accounts if account.synced), default=None)
    if heard is None or asked is None:
        return ""
    now = datetime.now(UTC)
    # The clock may have been ahead when it asked.
    if min(asked, now).astimezone().date() - heard < _TOO_QUIET:
        return ""
    year = "" if heard.year == now.astimezone().year else f", {heard.year}"
    return f"{bank} hasn't sent anything since {heard:%b} {heard.day}{year}."
