"""Typed parsing of Plaid JSON payloads; JSON numbers arrive as exact Decimal."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from ..validation import normalize_iso_date
from .plaid_client import PlaidApiError, malformed_response


@dataclass(frozen=True)
class ItemMeta:
    products: list[str]
    available_products: list[str]
    institution_id: str | None


@dataclass(frozen=True)
class AccountData:
    account_id: str
    name: str | None
    official_name: str | None
    mask: str | None
    type: str | None
    subtype: str | None
    current: Decimal | None
    iso_currency_code: object
    unofficial_currency_code: object


@dataclass(frozen=True)
class SecurityData:
    security_id: str
    name: str | None = None
    ticker_symbol: str | None = None
    type: str | None = None
    is_cash_equivalent: bool = False
    iso_currency_code: object = None
    unofficial_currency_code: object = None
    cusip: str | None = None
    isin: str | None = None
    close_price: Decimal | None = None
    close_price_as_of: str | None = None


@dataclass(frozen=True)
class HoldingData:
    account_id: str
    security_id: str
    quantity: Decimal | None
    institution_price: Decimal | None
    institution_price_as_of: str | None
    institution_price_datetime: str | None
    iso_currency_code: object
    unofficial_currency_code: object


@dataclass(frozen=True)
class TransactionData:
    transaction_id: str
    account_id: str
    amount: Decimal
    date: str
    pending: bool
    iso_currency_code: object
    unofficial_currency_code: object
    name: str | None
    merchant_name: str | None
    authorized_date: str | None
    category_primary: str | None
    category_detailed: str | None
    payment_channel: str | None


@dataclass(frozen=True)
class SyncPage:
    added: list[TransactionData]
    modified: list[TransactionData]
    removed: list[str]
    next_cursor: str  # "" only on a final page, while Plaid's transactions are not ready
    has_more: bool


class _Reader:
    """Field accessor over one Plaid JSON object that reports malformed fields uniformly."""

    def __init__(self, path: str, obj: object, what: str) -> None:
        if not isinstance(obj, dict):
            raise malformed_response(path, f"{what} must be an object")
        self._path = path
        self._obj: dict[str, Any] = obj
        self._what = what

    def _bad(self, key: str, expected: str) -> PlaidApiError:
        return malformed_response(self._path, f"{self._what}.{key} must be {expected}")

    def req_str(self, key: str) -> str:
        value = self._obj.get(key)
        if not isinstance(value, str) or not value.strip():
            raise self._bad(key, "a non-empty string")
        return value.strip()

    def opt_str(self, key: str) -> str | None:
        value = self._obj.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise self._bad(key, "a string")
        return value

    def raw(self, key: str) -> object:
        return self._obj.get(key)

    def opt_bool(self, key: str) -> bool:
        value = self._obj.get(key)
        if value is None:
            return False
        if not isinstance(value, bool):
            raise self._bad(key, "a boolean")
        return value

    def opt_decimal(self, key: str) -> Decimal | None:
        value = self._obj.get(key)
        if value is None:
            return None
        if isinstance(value, bool):
            raise self._bad(key, "a number")
        if isinstance(value, Decimal | int):
            result = Decimal(value)
        elif isinstance(value, str):
            try:
                result = Decimal(value.strip())
            except InvalidOperation as exc:
                raise self._bad(key, "a number") from exc
        else:
            raise self._bad(key, "a number")
        if not result.is_finite():
            raise self._bad(key, "a finite number")
        return result

    def req_decimal(self, key: str) -> Decimal:
        value = self.opt_decimal(key)
        if value is None:
            raise self._bad(key, "a number")
        return value

    def opt_date(self, key: str) -> str | None:
        value = self.opt_str(key)
        if value is None:
            return None
        try:
            return normalize_iso_date(value.strip(), field=key)
        except ValueError:
            return None

    def req_date(self, key: str) -> str:
        value = self.req_str(key)
        try:
            return normalize_iso_date(value, field=key)
        except ValueError as exc:
            raise self._bad(key, "a YYYY-MM-DD date") from exc

    def reader(self, key: str) -> _Reader | None:
        value = self._obj.get(key)
        if value is None:
            return None
        return _Reader(self._path, value, f"{self._what}.{key}")

    def objects(self, key: str) -> list[object]:
        value = self._obj.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise self._bad(key, "a list")
        return value

    def strings(self, key: str) -> list[str]:
        return [v for v in self.objects(key) if isinstance(v, str) and v.strip()]


def response_reader(path: str, response: dict[str, Any]) -> _Reader:
    return _Reader(path, response, "response")


def parse_item_meta(path: str, response: dict[str, Any]) -> ItemMeta | None:
    item = response_reader(path, response).reader("item")
    if item is None:
        return None
    products = list(dict.fromkeys([*item.strings("billed_products"), *item.strings("products")]))
    institution_id = item.opt_str("institution_id")
    return ItemMeta(
        products=products,
        available_products=list(dict.fromkeys(item.strings("available_products"))),
        institution_id=institution_id.strip()
        if institution_id and institution_id.strip()
        else None,
    )


def parse_accounts(path: str, response: dict[str, Any]) -> list[AccountData]:
    accounts: list[AccountData] = []
    for index, raw in enumerate(response_reader(path, response).objects("accounts")):
        acc = _Reader(path, raw, f"accounts[{index}]")
        balances = acc.reader("balances")
        accounts.append(
            AccountData(
                account_id=acc.req_str("account_id"),
                name=acc.opt_str("name"),
                official_name=acc.opt_str("official_name"),
                mask=acc.opt_str("mask"),
                type=acc.opt_str("type"),
                subtype=acc.opt_str("subtype"),
                current=balances.opt_decimal("current") if balances else None,
                iso_currency_code=balances.raw("iso_currency_code") if balances else None,
                unofficial_currency_code=(
                    balances.raw("unofficial_currency_code") if balances else None
                ),
            )
        )
    return accounts


def parse_investment_holdings(
    path: str, response: dict[str, Any]
) -> tuple[list[HoldingData], dict[str, SecurityData]]:
    reader = response_reader(path, response)
    securities: dict[str, SecurityData] = {}
    for index, raw in enumerate(reader.objects("securities")):
        sec = _Reader(path, raw, f"securities[{index}]")
        security_id = sec.req_str("security_id")
        securities[security_id] = SecurityData(
            security_id=security_id,
            name=sec.opt_str("name"),
            ticker_symbol=sec.opt_str("ticker_symbol"),
            type=sec.opt_str("type"),
            is_cash_equivalent=sec.opt_bool("is_cash_equivalent"),
            iso_currency_code=sec.raw("iso_currency_code"),
            unofficial_currency_code=sec.raw("unofficial_currency_code"),
            cusip=sec.opt_str("cusip"),
            isin=sec.opt_str("isin"),
            close_price=sec.opt_decimal("close_price"),
            close_price_as_of=sec.opt_date("close_price_as_of"),
        )
    holdings: list[HoldingData] = []
    for index, raw in enumerate(reader.objects("holdings")):
        hold = _Reader(path, raw, f"holdings[{index}]")
        holdings.append(
            HoldingData(
                account_id=hold.req_str("account_id"),
                security_id=hold.req_str("security_id"),
                quantity=hold.opt_decimal("quantity"),
                institution_price=hold.opt_decimal("institution_price"),
                institution_price_as_of=hold.opt_date("institution_price_as_of"),
                institution_price_datetime=hold.opt_str("institution_price_datetime"),
                iso_currency_code=hold.raw("iso_currency_code"),
                unofficial_currency_code=hold.raw("unofficial_currency_code"),
            )
        )
    return holdings, securities


def _parse_transaction(path: str, raw: object, what: str) -> TransactionData:
    txn = _Reader(path, raw, what)
    category = txn.reader("personal_finance_category")
    return TransactionData(
        transaction_id=txn.req_str("transaction_id"),
        account_id=txn.req_str("account_id"),
        amount=txn.req_decimal("amount"),
        date=txn.req_date("date"),
        pending=txn.opt_bool("pending"),
        iso_currency_code=txn.raw("iso_currency_code"),
        unofficial_currency_code=txn.raw("unofficial_currency_code"),
        name=txn.opt_str("name"),
        merchant_name=txn.opt_str("merchant_name"),
        authorized_date=txn.opt_date("authorized_date"),
        category_primary=category.opt_str("primary") if category else None,
        category_detailed=category.opt_str("detailed") if category else None,
        payment_channel=txn.opt_str("payment_channel"),
    )


def parse_sync_page(path: str, response: dict[str, Any]) -> SyncPage:
    reader = response_reader(path, response)
    removed: list[str] = []
    for index, raw in enumerate(reader.objects("removed")):
        if isinstance(raw, str) and raw.strip():
            removed.append(raw.strip())
        else:
            removed.append(_Reader(path, raw, f"removed[{index}]").req_str("transaction_id"))
    has_more = reader.raw("has_more")
    if not isinstance(has_more, bool):
        raise malformed_response(path, "response.has_more must be a boolean")
    # Plaid answers "" while the item's transactions are not ready yet; only a final page may.
    next_cursor = reader.raw("next_cursor")
    if not isinstance(next_cursor, str):
        raise malformed_response(path, "response.next_cursor must be a string")
    next_cursor = next_cursor.strip()
    if not next_cursor and has_more:
        raise malformed_response(path, "response.next_cursor must be non-empty when has_more")
    return SyncPage(
        added=[
            _parse_transaction(path, raw, f"added[{i}]")
            for i, raw in enumerate(reader.objects("added"))
        ],
        modified=[
            _parse_transaction(path, raw, f"modified[{i}]")
            for i, raw in enumerate(reader.objects("modified"))
        ],
        removed=removed,
        next_cursor=next_cursor,
        has_more=has_more,
    )
