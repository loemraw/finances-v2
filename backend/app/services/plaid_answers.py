"""What Plaid says about accounts, their transactions and what they hold, as the books need it.

Signs are turned around here, once: at Plaid an amount is positive if it leaves the account, and a
balance is positive for what a card or a loan owes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from ..money import canonicalize_quantity, plain
from ..schemas import Kind
from .bank_answers import (
    BankAccount,
    BankHolding,
    BankTransaction,
    UnfitError,
    UnreadableAccount,
    can_be_here,
    refuse_other_currency,
)
from .bank_http import NOT_READ, Json, dicts, text
from .bank_text import one_line
from .connections import Problem

WHO = "Plaid"
_KIND_OF = {
    "depository": Kind.CHECKING,
    "credit": Kind.CREDIT_CARD,
    "loan": Kind.LOAN,
    "investment": Kind.INVESTMENTS,
    "brokerage": Kind.INVESTMENTS,
}
_SAVINGS = {"savings", "money market", "cd", "hsa", "gic", "cash isa"}
_CASH = "CUR:"
_CENT = Decimal("0.01")
# As many digits as a binary number is sure to have right. Plaid says 1296.2250000000001.
_DIGITS = 15
_NONSENSE = Problem(message="Plaid says something about this account that the app can't read.")


def read_accounts(
    answer: Json, bank: str, heard: date | None
) -> tuple[dict[str, BankAccount], dict[str, UnreadableAccount]]:
    """The accounts, and those for which there's no balance to read.

    `heard` is when Plaid last got something from the bank.
    """
    found: dict[str, BankAccount] = {}
    unreadable: dict[str, UnreadableAccount] = {}
    for item in dicts(WHO, answer, "accounts"):
        key = text(item, "account_id")
        if not key:
            continue  # nobody could choose it
        name = one_line(text(item, "name") or text(item, "official_name")) or "Account"
        kind, last4 = _kind(item), one_line(text(item, "mask"))[-4:] or None
        balances = item.get("balances")
        balances = balances if isinstance(balances, dict) else {}
        asset = _currency(balances)
        problem = None
        if not asset:
            problem = Problem(message="The bank doesn't say which currency this account is in.")
        elif not can_be_here(asset):
            message = f"The app can't keep an account in this currency: {one_line(asset)}"
            problem = Problem(message=message)
        elif balances.get("current") is None:
            problem = Problem(message="The bank doesn't say what's in this account right now.")
        try:
            if not asset:
                raise ValueError
            balance = _number(balances.get("current"))
        except NOT_READ:
            unreadable[key] = UnreadableAccount(
                name, bank, asset, problem or _NONSENSE, kind=kind, last4=last4
            )
            continue
        found[key] = BankAccount(
            name=name,
            bank=bank,
            asset=asset,
            balance=-balance if kind in (Kind.CREDIT_CARD, Kind.LOAN) else balance,
            day=heard or date.today(),
            heard=heard,
            is_signed=True,
            kind=kind,
            last4=last4,
            cash_decimals=2 if text(balances, "iso_currency_code") else None,
            problem=problem,
        )
    return found, unreadable


def add_transactions(accounts: Mapping[str, BankAccount], transactions: Iterable[Json]) -> None:
    """Give each account its own. If one of them can't be read, the account gets none."""
    for item in transactions:
        account = accounts.get(text(item, "account_id"))
        if account is None or account.problem:
            continue
        try:
            sent = _read_transaction(item, account.asset)
        except NOT_READ:
            account.problem = _NONSENSE
        except UnfitError as exc:
            account.problem = Problem(message=str(exc))
        else:
            if sent is not None:
                account.transactions[sent.id] = sent
    for account in accounts.values():
        if account.problem:
            account.transactions = {}


def add_holdings(accounts: Mapping[str, BankAccount], answer: Json) -> None:
    """Give these investment accounts what they hold."""
    securities = {text(item, "security_id"): item for item in dicts(WHO, answer, "securities")}
    listed = {text(item, "account_id") for item in dicts(WHO, answer, "accounts")}
    for key, account in accounts.items():
        held = [item for item in dicts(WHO, answer, "holdings") if text(item, "account_id") == key]
        try:
            if key not in listed:
                raise ValueError
            holdings = [_read_holding(item, securities, account.asset) for item in held]
        except NOT_READ:
            account.problem = _NONSENSE
        except UnfitError as exc:
            account.problem = Problem(message=str(exc))
        else:
            account.holdings = list(filter(None, holdings))


def last_update(item: Json, product: str) -> datetime | None:
    """When Plaid last got something from the bank, as `/item/get` says."""
    try:
        return read_moment(item["status"][product]["last_successful_update"])
    except NOT_READ:
        return None


def last_heard(item: Json, product: str) -> date | None:
    """The day of that."""
    moment = last_update(item, product)
    return min(moment.astimezone().date(), date.today()) if moment else None


def read_moment(said: str) -> datetime:
    """Raises one of `NOT_READ` if it isn't one."""
    moment = datetime.fromisoformat(said)
    return moment.replace(tzinfo=moment.tzinfo or UTC)


def _kind(item: Json) -> Kind:
    kind = _KIND_OF.get(text(item, "type"), Kind.OTHER)
    is_savings = kind is Kind.CHECKING and text(item, "subtype") in _SAVINGS
    return Kind.SAVINGS if is_savings else kind


def _read_transaction(item: Json, currency: str) -> BankTransaction | None:
    """None for one that hasn't posted yet."""
    if item.get("pending"):
        return None
    name = text(item, "name")
    called = one_line(name) or "a transaction"
    refuse_other_currency(WHO, called, _currency(item) or currency, currency)
    posted = date.fromisoformat(item["date"])
    happened = item.get("authorized_date")
    if not (transaction_id := text(item, "transaction_id")):
        raise ValueError  # without one, there's no telling what's new
    return BankTransaction(
        id=transaction_id,
        day=min(date.fromisoformat(happened) if happened else posted, date.today()),
        is_day_known=bool(happened),
        posted=posted,
        amount=-_number(item["amount"]),
        payee=text(item, "merchant_name") or name,
        description=text(item, "original_description") or name,
        memo="",
    )


def _read_holding(item: Json, securities: Mapping[str, Json], currency: str) -> BankHolding | None:
    """None for cash, which is what's left of the balance."""
    security = securities[text(item, "security_id")]
    symbol, name = text(security, "ticker_symbol"), text(security, "name")
    shares = _number(item["quantity"])
    if symbol.upper().startswith(_CASH) or not shares:
        return None
    if not (symbol or name):
        raise UnfitError("Plaid lists something in this account without its name.")
    called = one_line(symbol or name)
    refuse_other_currency(WHO, called, _currency(item) or currency, currency)
    price, value = (
        None if item.get(key) is None else _number(item[key])
        for key in ("institution_price", "institution_value")
    )
    # The price has more digits than the value, but for a bond it can be that of 100.
    if price is not None and (value is None or abs(shares * price - value) < _CENT):
        value = shares * price
    if value is None:
        raise UnfitError(f"Plaid doesn't say what {called} is worth.")
    return BankHolding(symbol=symbol, name=name, shares=shares, value=value)


def _currency(item: Json) -> str:
    return (text(item, "iso_currency_code") or text(item, "unofficial_currency_code")).upper()


def _number(given: Any) -> Decimal:
    if isinstance(given, bool) or not isinstance(given, int | Decimal):
        raise TypeError
    number = plain(Decimal(f"{Decimal(given):.{_DIGITS}g}"))
    canonicalize_quantity(number)  # raises for more digits than the app keeps
    return Decimal(number)
