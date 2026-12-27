"""What the pages show about the accounts at a bank, and keeping it until the next sync."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime

from ..money import plain
from ..schemas import AmountOut, BankAccountOut, ConnectionOut
from .bank_answers import Answer, BankAccount
from .connections import Kept, KeptAccount, Shared
from .overview import identities, shown_problem

# What accounts.journal says about each account.
type TagsOf = Mapping[str, Mapping[str, str]]


def how_shared(kept: Kept, key: str, *, began: datetime | None = None) -> Shared | None:
    """How an account that the bank has now was shared, if its history may be on its way.

    `began` is when someone went to Plaid's page for that, if the app knows of it.
    """
    last = kept.accounts.get(key)
    if last and last.gone is None:
        return last.shared
    if not kept.accounts:
        return None  # it came with the connection
    now = datetime.now(UTC)
    # Otherwise it can have been any time since the bank last didn't have it.
    began = began or kept.listed or now
    return Shared(began=began, found=now, gone=last.gone if last else None)


def remember(kept: Kept, answer: Answer, *, began: datetime | None = None) -> None:
    """Keep what the pages show, for the time until the next sync, and what's known of each."""
    before = kept.accounts
    shared = {
        key: None if key in answer.complete else how_shared(kept, key, began=began)
        for key in (*answer.accounts, *answer.unreadable)
    }
    kept.name = answer.name or kept.name
    kept.problem = answer.problem
    kept.accounts = {
        key: KeptAccount(
            name=account.name,
            bank=account.bank,
            asset=account.asset,
            balance=account.balance,
            day=str(account.day),
            holdings=_holdings(account, before.get(key)),
            problem=account.problem,
            is_signed=account.is_signed,
            kind=account.kind,
            last4=account.last4,
            synced=before[key].synced if key in before else None,
            shared=shared[key],
        )
        for key, account in answer.accounts.items()
    }
    for key, unreadable in answer.unreadable.items():
        last = before.get(key)
        if last and last.balance is not None:
            now = {"problem": unreadable.problem, "is_listed": True, "gone": None}
            kept.accounts[key] = last.model_copy(update=now | {"shared": shared[key]})
        else:
            kept.accounts[key] = KeptAccount(
                name=unreadable.name,
                bank=unreadable.bank,
                asset=unreadable.asset,
                balance=None,
                day=None,
                holdings=0,
                problem=unreadable.problem,
                kind=unreadable.kind,
                last4=unreadable.last4,
                shared=shared[key],
            )
    for key, last in before.items():
        if key in kept.accounts or (key not in answer.missing and answer.is_incomplete):
            continue
        now = {"problem": answer.missing.get(key), "is_listed": False}
        kept.accounts[key] = last.model_copy(update=now | {"gone": last.gone or date.today()})
    kept.listed = datetime.now(UTC)


def shown(
    connection_id: str,
    prefix: str,
    kept: Kept,
    tags_of: TagsOf,
    *,
    next_sync: datetime | None,
    is_syncing: bool,
    is_waiting: bool,
) -> ConnectionOut:
    here = {tags["synced"]: name for name, tags in tags_of.items() if tags.get("synced")}
    known = identities(here.values(), tags_of)
    accounts = []
    for key, account in kept.accounts.items():
        name = here.get(f"{prefix}{key}")
        if name is None and not account.is_listed:
            continue  # nothing can be done with it any more
        identity = known[name] if name is not None else None
        balance, asks_owed = None, False
        if account.balance is not None:
            has, is_signed = account.balance, account.is_signed
            if identity is not None:
                has = identity.has(has, is_signed=is_signed)
                asks_owed = identity.asks_owed(account.balance, is_signed=is_signed)
            balance = AmountOut(asset=account.asset, quantity=plain(has))
        problem = identity.problem_at(account) if identity else account.problem
        accounts.append(
            BankAccountOut(
                id=key,
                name=account.name,
                bank=account.bank,
                balance=balance,
                balance_date=account.day,
                holdings=account.holdings,
                account=name,
                problem=shown_problem(problem),
                listed=account.is_listed,
                owed=identity.owed if identity and not account.is_signed else None,
                asks_owed=asks_owed,
                kind=account.kind,
                last4=account.last4,
            )
        )
    return ConnectionOut(
        id=connection_id,
        provider=kept.provider,
        name=kept.name,
        synced=kept.synced,
        next_sync=next_sync,
        syncing=is_syncing,
        waiting_for_history=is_waiting,
        last_sync=kept.last_sync,
        problem=shown_problem(kept.problem),
        accounts=accounts,
    )


def _holdings(account: BankAccount, before: KeptAccount | None) -> int:
    if account.holdings is None:
        return before.holdings if before else 0
    return len(account.holdings)
