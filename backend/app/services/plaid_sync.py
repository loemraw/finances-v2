"""Plaid item sync: fetch every upstream payload first, then apply them in one ledger commit.

Upstream failures never leave partial writes: the fetch phase performs no DB writes, and the
apply phase runs inside a single `ledger_commit(actor="plaid_sync")` that rolls back whole.
Every commit goes through `item_commit`, so an item disconnected meanwhile is never written.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..ledger import ledger_commit
from ..models import (
    Account,
    Asset,
    AssetRate,
    Holding,
    HoldingSnapshot,
    PlaidAccount,
    PlaidHolding,
    PlaidItem,
    PlaidSecurity,
    PlaidTransaction,
    Transaction,
)
from ..money import (
    canonicalize_decimal_value,
    canonicalize_rate,
    negate_amount,
    sum_decimals,
)
from ..schemas import PlaidSyncItemResultOut
from ..validation import normalize_utc_timestamp, utc_now_iso
from .accounts import get_or_create_unknown_asset
from .errors import ConflictError
from .plaid_client import PlaidApiError, PlaidClient, decrypt_access_token, malformed_response
from .plaid_links import (
    BALANCE_KEY,
    SECURITY_KEY_PREFIX,
    give_asset,
    is_currency_ticker,
    is_unidentified_cash,
    move_currencyless_transactions,
    pick_currency_symbol,
    security_symbol,
    split_children,
    ticker_asset_symbol,
)
from .plaid_payloads import (
    AccountData,
    HoldingData,
    ItemMeta,
    SecurityData,
    TransactionData,
    parse_accounts,
    parse_investment_holdings,
    parse_item_meta,
    parse_sync_page,
)
from .transactions import apply_soft_delete, load_active_children, load_transfer_counterparts

SYNC_ACTOR = "plaid_sync"
CLOSED_POSITION_NOTE = "Position closed in Plaid sync"
TRANSACTIONS_SYNC_PAGE_SIZE = 500
MAX_TRANSACTIONS_SYNC_ATTEMPTS = 3
MUTATION_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
REFUSED_PRODUCT_CODES = frozenset(
    {
        "PRODUCTS_NOT_SUPPORTED",
        "PRODUCT_NOT_READY",
        "ADDITIONAL_CONSENT_REQUIRED",
        "INVALID_PRODUCT",
    }
)
REFUSED_INVESTMENTS_CODES = REFUSED_PRODUCT_CODES | {"NO_INVESTMENT_ACCOUNTS"}
NEGATED_BALANCE_TYPES = frozenset({"credit", "loan"})


def clip(value: str | None, max_length: int) -> str | None:
    """Trim provider text to a column's length; blank becomes None."""
    if value is None:
        return None
    cleaned = value.strip()[:max_length].rstrip()
    return cleaned or None


def derive_payee(merchant_name: str | None, name: str | None) -> str | None:
    return clip(merchant_name, 160) or clip(name, 160)


def _end_of_day(day: str | None) -> str | None:
    return f"{day}T23:59:59Z" if day else None


def _utc_or_none(raw: str | None) -> str | None:
    if raw is None:
        return None
    try:
        return normalize_utc_timestamp(raw, field="institution_price_datetime")
    except ValueError:
        return None


def _price_candidate(
    holding: HoldingData, security: SecurityData | None, now: str
) -> tuple[Decimal, str] | None:
    price = holding.institution_price
    if price is not None and price >= 0:
        as_of = (
            _utc_or_none(holding.institution_price_datetime)
            or _end_of_day(holding.institution_price_as_of)
            or now
        )
        return price, as_of
    if security is not None and security.close_price is not None and security.close_price >= 0:
        return security.close_price, _end_of_day(security.close_price_as_of) or now
    return None


# ---------------------------------------------------------------------------
# Fetch phase (no DB writes)
# ---------------------------------------------------------------------------


@dataclass
class FetchedItem:
    accounts: list[AccountData]
    item_meta: ItemMeta | None
    holdings: list[HoldingData] | None = None
    investments_refused: bool = False
    securities: dict[str, SecurityData] = field(default_factory=dict)
    added: list[TransactionData] = field(default_factory=list)
    modified: list[TransactionData] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    next_cursor: str | None = None
    warnings: list[str] = field(default_factory=list)


def _fetch_transactions(
    client: PlaidClient, access_token: str, cursor: str | None, fetched: FetchedItem
) -> None:
    path = "/transactions/sync"
    for attempt in range(1, MAX_TRANSACTIONS_SYNC_ATTEMPTS + 1):
        added: list[TransactionData] = []
        modified: list[TransactionData] = []
        removed: list[str] = []
        next_cursor = cursor
        try:
            while True:
                body: dict[str, Any] = {
                    "access_token": access_token,
                    "count": TRANSACTIONS_SYNC_PAGE_SIZE,
                }
                if next_cursor:
                    body["cursor"] = next_cursor
                page = parse_sync_page(path, client.post(path, body))
                added.extend(page.added)
                modified.extend(page.modified)
                removed.extend(page.removed)
                next_cursor = page.next_cursor
                if not page.has_more:
                    break
        except PlaidApiError as exc:
            if exc.error_code == MUTATION_DURING_PAGINATION and attempt < (
                MAX_TRANSACTIONS_SYNC_ATTEMPTS
            ):
                continue
            if exc.error_code in REFUSED_PRODUCT_CODES:
                fetched.warnings.append(
                    f"Transactions were not synced ({exc.error_code}); will retry next sync"
                )
                return
            raise
        if not next_cursor:
            # Not ready yet: keep the saved cursor so the next sync starts from it.
            fetched.warnings.append("Transactions are not ready in Plaid yet; will retry next sync")
            return
        fetched.added, fetched.modified, fetched.removed = added, modified, removed
        fetched.next_cursor = next_cursor
        return


def fetch_item(
    client: PlaidClient,
    access_token: str,
    *,
    stored_products: list[str],
    cursor: str | None,
    refresh_balances: bool,
) -> FetchedItem:
    """Call the Plaid endpoints of the products the item has; raises PlaidApiError when one fails.

    Account types never decide this: calling an endpoint can add its product to the item, and
    Plaid bills some products monthly.
    """
    accounts_path = "/accounts/balance/get" if refresh_balances else "/accounts/get"
    response = client.post(accounts_path, {"access_token": access_token})
    fetched = FetchedItem(
        accounts=parse_accounts(accounts_path, response),
        item_meta=parse_item_meta(accounts_path, response),
    )
    products = fetched.item_meta.products if fetched.item_meta else stored_products

    if "investments" in products:
        path = "/investments/holdings/get"
        try:
            fetched.holdings, fetched.securities = parse_investment_holdings(
                path, client.post(path, {"access_token": access_token})
            )
        except PlaidApiError as exc:
            if exc.error_code not in REFUSED_INVESTMENTS_CODES:
                raise
            fetched.investments_refused = True
            fetched.warnings.append(f"Investment holdings were not synced ({exc.error_code})")

    if "transactions" in products:
        _fetch_transactions(client, access_token, cursor, fetched)
    return fetched


# ---------------------------------------------------------------------------
# Apply phase (inside one ledger commit)
# ---------------------------------------------------------------------------


@dataclass
class SyncCounts:
    accounts_created: int = 0
    accounts_updated: int = 0
    holdings_updated: int = 0
    snapshots_created: int = 0
    rates_created: int = 0
    transactions_added: int = 0
    transactions_modified: int = 0
    transactions_removed: int = 0
    transactions_skipped_pending: int = 0


def _assign(row: object, values: dict[str, object]) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    return changed


class _SyncApplier:
    def __init__(self, session: Session, item: PlaidItem, now: str, warnings: list[str]) -> None:
        self.session = session
        self.item = item
        self.now = now
        self.counts = SyncCounts()
        self.warnings: list[str] = []
        for warning in warnings:
            self.warn(warning)
        self._assets_by_symbol: dict[str, Asset] = {}
        self._security_rows: dict[str, PlaidSecurity] = {}
        self._plaid_accounts: dict[str, PlaidAccount] = {}
        self._plaid_accounts_by_account: dict[int, PlaidAccount] = {}
        self._accounts: dict[int, Account] = {}
        self._plaid_holdings: dict[tuple[int, str], PlaidHolding] = {}
        self._holdings: dict[int, dict[int, Holding]] = {}
        self._holdings_by_id: dict[int, Holding] = {}
        # Reported positions that can have a price, with the asset Plaid's data gives them.
        self._priced: list[tuple[HoldingData, SecurityData | None, Asset]] = []
        # Transactions that keep fields Plaid changed, for `_warn_kept_fields`: (transaction,
        # label, amount lock, whether it was in Unknown Currency, fields).
        self._kept_fields: list[tuple[Transaction, str, str | None, bool, list[str]]] = []

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def canonical(self, value: Decimal, field_name: str) -> str:
        try:
            return canonicalize_decimal_value(value, field=field_name)
        except ValueError as exc:
            raise malformed_response("sync", f"{field_name} {value} cannot be stored") from exc

    # -- loading -----------------------------------------------------------

    def _load(self, fetched: FetchedItem) -> None:
        plaid_accounts = self.session.scalars(
            select(PlaidAccount).where(PlaidAccount.plaid_item_id == self.item.id)
        ).all()
        for pa in plaid_accounts:
            self._track_plaid_account(pa)
        account_ids = list(self._plaid_accounts_by_account)
        for account in self.session.scalars(select(Account).where(Account.id.in_(account_ids))):
            self._accounts[account.id] = account
        for holding in self.session.scalars(
            select(Holding).where(Holding.account_id.in_(account_ids))
        ):
            self._track_holding(holding)
        for ph in self.session.scalars(
            select(PlaidHolding).where(
                PlaidHolding.plaid_account_id.in_([pa.id for pa in plaid_accounts])
            )
        ):
            self._plaid_holdings[(ph.plaid_account_id, ph.external_key)] = ph
        security_ids = list(fetched.securities) + [h.security_id for h in fetched.holdings or []]
        for row in self.session.scalars(
            select(PlaidSecurity).where(PlaidSecurity.external_security_id.in_(security_ids))
        ):
            self._security_rows[row.external_security_id] = row

    def _track_plaid_account(self, pa: PlaidAccount) -> None:
        self._plaid_accounts[pa.external_account_id] = pa
        self._plaid_accounts_by_account[pa.account_id] = pa

    def _track_holding(self, holding: Holding) -> None:
        self._holdings.setdefault(holding.account_id, {})[holding.asset_id] = holding
        self._holdings_by_id[holding.id] = holding

    # -- assets ------------------------------------------------------------

    def _unknown_asset(self) -> Asset:
        return get_or_create_unknown_asset(self.session, now=self.now)

    def _existing_symbol_asset(self, symbol: str) -> Asset | None:
        cached = self._assets_by_symbol.get(symbol)
        if cached is not None:
            return cached
        found = self.session.scalars(select(Asset).where(Asset.symbol == symbol)).first()
        if found is not None:
            self._assets_by_symbol[symbol] = found
        return found

    def _create_asset(self, name: str, symbol: str | None) -> Asset:
        asset = Asset(
            name=name,
            symbol=symbol,
            is_unknown=False,
            notes=None,
            created_at=self.now,
            updated_at=self.now,
        )
        self.session.add(asset)
        self.session.flush()
        if symbol is not None:
            self._assets_by_symbol[symbol] = asset
        return asset

    def _symbol_asset(self, symbol: str) -> Asset:
        return self._existing_symbol_asset(symbol) or self._create_asset(symbol, symbol)

    def _currency_asset(self, iso: object, unofficial: object) -> Asset | None:
        symbol, _ = pick_currency_symbol(iso, unofficial)
        return self._symbol_asset(symbol) if symbol else None

    def _identified_asset(self, symbol: str, data: SecurityData) -> Asset:
        """The asset for a security's symbol, named after the security unless it is a currency."""
        existing = self._existing_symbol_asset(symbol)
        if existing is not None:
            return existing
        is_currency = ticker_asset_symbol(data.ticker_symbol) is None or is_currency_ticker(
            data.ticker_symbol
        )
        return self._create_asset(symbol if is_currency else clip(data.name, 120) or symbol, symbol)

    def _security_row(self, security_id: str, data: SecurityData | None) -> PlaidSecurity:
        row = self._security_rows.get(security_id)
        if row is not None and data is None:
            return row
        sec = data or SecurityData(security_id=security_id)
        is_new = row is None
        if row is None:
            row = PlaidSecurity(external_security_id=security_id, created_at=self.now)
            self._security_rows[security_id] = row
        needs_asset = is_new or is_unidentified_cash(row)
        values: dict[str, object] = {
            "ticker_symbol": clip(sec.ticker_symbol, 32),
            "name": clip(sec.name, 200),
            "plaid_type": clip(sec.type, 64),
            "is_cash_equivalent": sec.is_cash_equivalent,
            **_currency_codes(sec),
            "cusip": clip(sec.cusip, 32),
            "isin": clip(sec.isin, 32),
        }
        symbol = security_symbol(
            sec.ticker_symbol, sec.type, sec.iso_currency_code, sec.unofficial_currency_code
        )
        if needs_asset and symbol is not None:
            values["asset_id"] = self._identified_asset(symbol, sec).id
        if _assign(row, values) or is_new:
            row.updated_at = self.now
        if is_new:
            self.session.add(row)
            self.session.flush()
        return row

    def _holding_currency(self, entry: HoldingData) -> str | None:
        """The currency that identifies this position because its cash security has none."""
        row = self._security_rows.get(entry.security_id)
        if row is None or not is_unidentified_cash(row):
            return None
        symbol, _ = pick_currency_symbol(entry.iso_currency_code, entry.unofficial_currency_code)
        return symbol

    def _position_asset(self, row: PlaidSecurity, ph: PlaidHolding | None) -> Asset:
        """The asset for a position whose own currency does not identify it."""
        if ph is not None and is_unidentified_cash(row):
            return self.session.get_one(Asset, ph.imported_asset_id)
        if row.asset_id is None:
            own = self._create_asset(clip(row.name, 120) or row.external_security_id[:120], None)
            row.asset_id = row.own_asset_id = own.id
            row.updated_at = self.now
            return own
        return self.session.get_one(Asset, row.asset_id)

    def _position_keys(
        self, pa: PlaidAccount, entries: list[HoldingData]
    ) -> dict[tuple[str, str | None], str]:
        """The link key for each security and holding currency on one account.

        Nearly always one per security. Cash held in several currencies gets a link for each, so
        that each keeps its own holding and any asset the user chose.
        """
        currencies: dict[str, list[str | None]] = {}
        for entry in entries:
            seen = currencies.setdefault(entry.security_id, [])
            currency = self._holding_currency(entry)
            if currency not in seen:
                seen.append(currency)
        keys: dict[tuple[str, str | None], str] = {}
        for security_id, symbols in currencies.items():
            main_key = f"{SECURITY_KEY_PREFIX}{security_id}"
            own_keys = {symbol: f"{main_key}:{symbol or ''}" for symbol in symbols}
            link = self._plaid_holdings.get((pa.id, main_key))
            unlinked = [s for s in symbols if (pa.id, own_keys[s]) not in self._plaid_holdings]
            main: list[str | None] = []
            if link is not None:
                linked, _ = pick_currency_symbol(
                    link.iso_currency_code, link.unofficial_currency_code
                )
                main = [s for s in unlinked if s == linked]
            main = main or [s for s in unlinked if s is None] or unlinked[:1]
            for symbol in symbols:
                keys[security_id, symbol] = main_key if symbol in main else own_keys[symbol]
        return keys

    # -- accounts ----------------------------------------------------------

    def _upsert_account(self, data: AccountData) -> None:
        name = clip(data.name, 120) or clip(data.official_name, 120) or "Plaid account"
        mask = clip(data.mask, 16)
        metadata: dict[str, object] = {
            "plaid_name": name,
            "official_name": clip(data.official_name, 200),
            "plaid_type": clip(data.type, 32) or "other",
            "plaid_subtype": clip(data.subtype, 64),
            **_currency_codes(data),
        }
        pa = self._plaid_accounts.get(data.account_id)
        if pa is None:
            account = Account(
                name=name,
                source="plaid",
                institution_name=self.item.institution_name,
                mask=mask,
                status="active",
                archived_at=None,
                notes=None,
                created_at=self.now,
                updated_at=self.now,
            )
            self.session.add(account)
            self.session.flush()
            pa = PlaidAccount(
                plaid_item_id=self.item.id,
                account_id=account.id,
                external_account_id=data.account_id,
                created_at=self.now,
                updated_at=self.now,
                **metadata,
            )
            self.session.add(pa)
            self.session.flush()
            self._track_plaid_account(pa)
            self._accounts[account.id] = account
            self.counts.accounts_created += 1
            return

        link_changed = _assign(pa, metadata)
        if link_changed:
            pa.updated_at = self.now
        account = self._accounts[pa.account_id]
        backfill: dict[str, object] = {}
        if account.institution_name is None and self.item.institution_name:
            backfill["institution_name"] = self.item.institution_name
        if account.mask is None and mask:
            backfill["mask"] = mask
        if backfill:
            _assign(account, backfill)
            account.updated_at = self.now
        if link_changed or backfill:
            self.counts.accounts_updated += 1

    # -- holdings ----------------------------------------------------------

    def _holding_on(self, account_id: int, asset_id: int) -> Holding | None:
        return self._holdings.get(account_id, {}).get(asset_id)

    def _set_quantity(self, holding: Holding, quantity: str, *, note: str | None = None) -> None:
        if holding.quantity == quantity:
            return
        holding.quantity = quantity
        holding.as_of = self.now
        holding.updated_at = self.now
        self._add_snapshot(holding, quantity, note)

    def _add_snapshot(self, holding: Holding, quantity: str, note: str | None) -> None:
        self.session.add(
            HoldingSnapshot(
                holding_id=holding.id,
                quantity=quantity,
                as_of=self.now,
                source="plaid",
                note=note,
                created_at=self.now,
            )
        )
        self.counts.holdings_updated += 1
        self.counts.snapshots_created += 1

    def _upsert_holding(self, account_id: int, asset_id: int, quantity: str) -> Holding:
        existing = self._holding_on(account_id, asset_id)
        if existing is not None:
            self._set_quantity(existing, quantity)
            return existing
        holding = Holding(
            account_id=account_id,
            asset_id=asset_id,
            source="plaid",
            quantity=quantity,
            as_of=self.now,
            notes=None,
            created_at=self.now,
            updated_at=self.now,
        )
        self.session.add(holding)
        self.session.flush()
        self._track_holding(holding)
        self._add_snapshot(holding, quantity, None)
        return holding

    def _move_holding(self, holding: Holding, asset_id: int) -> None:
        """Re-point a holding at another asset in place, keeping its snapshot history."""
        del self._holdings[holding.account_id][holding.asset_id]
        holding.asset_id = asset_id
        holding.updated_at = self.now
        self.session.flush()
        self._track_holding(holding)

    def _is_user_chosen(self, ph: PlaidHolding) -> bool:
        return self._holdings_by_id[ph.holding_id].asset_id != ph.imported_asset_id

    def _route(self, ph: PlaidHolding, resolved: Asset, *, in_place: bool) -> tuple[int, int]:
        """Pick (target asset, imported asset) for a previously linked balance or position.

        With `in_place`, the linked holding itself takes a newly resolved asset, unless the
        account already holds that asset or another Plaid entry shares the holding.
        """
        holding = self._holdings_by_id[ph.holding_id]
        if self._is_user_chosen(ph):
            return holding.asset_id, ph.imported_asset_id
        if (
            in_place
            and self._holding_on(holding.account_id, resolved.id) is None
            and not any(
                other is not ph and other.holding_id == holding.id
                for other in self._plaid_holdings.values()
            )
        ):
            self._move_holding(holding, resolved.id)
            ph.imported_asset_id = resolved.id
            ph.updated_at = self.now
        return resolved.id, resolved.id

    def _link(
        self,
        pa: PlaidAccount,
        key: str,
        holding: Holding,
        imported: int,
        source: AccountData | HoldingData,
    ) -> None:
        values: dict[str, object] = {
            "holding_id": holding.id,
            "imported_asset_id": imported,
            **_currency_codes(source),
        }
        ph = self._plaid_holdings.get((pa.id, key))
        if ph is None:
            ph = PlaidHolding(
                plaid_account_id=pa.id,
                external_key=key,
                created_at=self.now,
                updated_at=self.now,
                **values,
            )
            self.session.add(ph)
            self._plaid_holdings[(pa.id, key)] = ph
        elif _assign(ph, values):
            ph.updated_at = self.now

    def _sync_balance(self, pa: PlaidAccount, account: Account, data: AccountData) -> None:
        ph = self._plaid_holdings.get((pa.id, BALANCE_KEY))
        if data.current is None:
            if ph is not None and _assign(ph, _currency_codes(data)):
                ph.updated_at = self.now
            outcome = "kept its last balance" if ph is not None else "no balance was recorded"
            self.warn(f"Plaid sent no balance for account {pa.plaid_name!r}; {outcome}")
            return
        quantity = self.canonical(data.current, "quantity")
        if pa.plaid_type in NEGATED_BALANCE_TYPES:
            quantity = negate_amount(quantity)
        label = f"Plaid account {pa.plaid_name!r}"
        resolved = self._currency_asset(data.iso_currency_code, data.unofficial_currency_code)
        previous = self._holdings_by_id[ph.holding_id] if ph is not None else None
        previous_asset_id = previous.asset_id if previous is not None else None
        current = (
            self.session.get_one(Asset, previous.asset_id)
            if previous is not None
            else resolved or self._unknown_asset()
        )
        if resolved is None:
            resolved = current
            if ph is None or not self._is_user_chosen(ph):
                self.warn(
                    _unknown_currency_warning(label)
                    if current.is_unknown
                    else _kept_asset_warning(label, current)
                )
        if ph is None:
            target_asset = imported = resolved.id
        else:
            target_asset, imported = self._route(ph, resolved, in_place=current.is_unknown)
        target = self._upsert_holding(account.id, target_asset, quantity)
        self._link(pa, BALANCE_KEY, target, imported, data)
        if (
            previous is not None
            and target.id != previous.id
            and previous.source == "plaid"
            and not any(other.holding_id == previous.id for other in self._plaid_holdings.values())
        ):
            self._set_quantity(previous, "0", note=CLOSED_POSITION_NOTE)
        if target_asset != previous_asset_id and not resolved.is_unknown:
            move_currencyless_transactions(
                self.session, pa, target_asset, now=self.now, include_reconciled=False
            )

    def _sync_positions(
        self,
        pa: PlaidAccount,
        account: Account,
        holdings: list[HoldingData],
        securities: dict[str, SecurityData],
    ) -> None:
        totals: dict[int, list[Decimal]] = {}
        links: list[tuple[str, int, int, HoldingData]] = []
        # A null quantity is missing data, not a sale: its linked holding stays as it is.
        unreported: set[int] = set()
        for entry in holdings:
            if entry.quantity is not None:
                self._security_row(entry.security_id, securities.get(entry.security_id))
        keys = self._position_keys(pa, holdings)
        for entry in holdings:
            currency = self._holding_currency(entry)
            key = keys[entry.security_id, currency]
            ph = self._plaid_holdings.get((pa.id, key))
            if entry.quantity is None:
                if ph is not None:
                    unreported.add(ph.holding_id)
                    if _assign(ph, _currency_codes(entry)):
                        ph.updated_at = self.now
                continue
            security = securities.get(entry.security_id)
            row = self._security_rows[entry.security_id]
            asset = self._symbol_asset(currency) if currency else self._position_asset(row, ph)
            lacks_identity = currency is None and is_unidentified_cash(row)
            is_placeholder = lacks_identity and asset.id == row.own_asset_id
            if not is_placeholder:
                self._priced.append((entry, security, asset))
            label = f"Plaid security {_security_label(entry.security_id, security)!r}"
            if lacks_identity and (ph is None or not self._is_user_chosen(ph)):
                if is_placeholder:
                    self.warn(
                        f"{label} has neither a ticker nor a currency; "
                        "recorded as its own holding without a price"
                    )
                else:
                    self.warn(_kept_asset_warning(label, asset))
            if ph is None:
                target_asset, imported = asset.id, asset.id
            else:
                target_asset, imported = self._route(ph, asset, in_place=True)
            totals.setdefault(target_asset, []).append(entry.quantity)
            links.append((key, target_asset, imported, entry))

        present: set[int] = set()
        for asset_id, quantities in totals.items():
            quantity = self.canonical(sum_decimals(quantities), "quantity")
            present.add(self._upsert_holding(account.id, asset_id, quantity).id)
        for key, target_asset, imported, entry in links:
            self._link(pa, key, self._holdings[account.id][target_asset], imported, entry)

        kept = present | unreported
        for holding in list(self._holdings.get(account.id, {}).values()):
            if holding.source == "plaid" and holding.id not in kept and holding.quantity != "0":
                self._set_quantity(holding, "0", note=CLOSED_POSITION_NOTE)

    def _has_synced_positions(self, pa: PlaidAccount) -> bool:
        return any(
            plaid_account_id == pa.id and key.startswith(SECURITY_KEY_PREFIX)
            for plaid_account_id, key in self._plaid_holdings
        )

    def _sync_rates(self) -> None:
        candidates: dict[tuple[int, int], tuple[str, str]] = {}
        for entry, security, asset in self._priced:
            candidate = _price_candidate(entry, security, self.now)
            quote = self._currency_asset(entry.iso_currency_code, entry.unofficial_currency_code)
            if quote is None and security is not None:
                quote = self._currency_asset(
                    security.iso_currency_code, security.unofficial_currency_code
                )
            if quote is None:
                if candidate is not None:
                    label = _security_label(entry.security_id, security)
                    self.warn(f"Skipped price for Plaid security {label!r}: no valid currency")
                continue
            if quote.id == asset.id or candidate is None:
                continue
            price, as_of = candidate
            rate = canonicalize_rate(self.canonical(price, "rate"))
            key = (asset.id, quote.id)
            previous = candidates.get(key)
            if previous is None or as_of >= previous[0]:
                candidates[key] = (as_of, rate)

        for (asset_id, quote_id), (as_of, rate) in candidates.items():
            latest = self.session.scalars(
                select(AssetRate.rate)
                .where(
                    AssetRate.asset_id == asset_id,
                    AssetRate.quote_asset_id == quote_id,
                    AssetRate.as_of <= as_of,
                )
                .order_by(AssetRate.as_of.desc(), AssetRate.id.desc())
                .limit(1)
            ).first()
            if latest == rate:
                continue
            self.session.add(
                AssetRate(
                    asset_id=asset_id,
                    quote_asset_id=quote_id,
                    rate=rate,
                    as_of=as_of,
                    source="plaid",
                    note=None,
                    created_at=self.now,
                )
            )
            self.counts.rates_created += 1

    # -- transactions ------------------------------------------------------

    def _balance_asset(self, pa: PlaidAccount) -> Asset | None:
        """The real asset of the account's balance, if it has one."""
        ph = self._plaid_holdings.get((pa.id, BALANCE_KEY))
        if ph is None:
            return None
        asset = self.session.get_one(Asset, self._holdings_by_id[ph.holding_id].asset_id)
        return None if asset.is_unknown else asset

    def _known_asset(self, mapping: PlaidTransaction, tx: Transaction) -> Asset | None:
        """The real asset for a transaction in Unknown Currency, once Plaid's data gives one."""
        if mapping.iso_currency_code or mapping.unofficial_currency_code:
            # Plaid's own code, which was resolved to this asset when it arrived.
            asset = self.session.get_one(Asset, mapping.imported_asset_id)
            return None if asset.is_unknown else asset
        pa = self._plaid_accounts.get(mapping.plaid_account_id)
        if pa is None or pa.account_id != tx.account_id:
            return None
        return self._balance_asset(pa) or self._currency_asset(
            pa.iso_currency_code, pa.unofficial_currency_code
        )

    def _settle_unknown_transactions(self) -> None:
        """Give every transaction still in Unknown Currency its real asset, if known by now."""
        self.session.flush()
        rows = self.session.execute(
            select(PlaidTransaction, Transaction)
            .join(Transaction, Transaction.id == PlaidTransaction.transaction_id)
            .join(Asset, Asset.id == Transaction.asset_id)
            .join(Account, Account.id == Transaction.account_id)
            .where(
                PlaidTransaction.plaid_item_id == self.item.id,
                Asset.is_unknown.is_(True),
                Account.status == "active",
            )
        ).all()
        for mapping, tx in rows:
            asset = self._known_asset(mapping, tx)
            if asset is not None:
                give_asset(
                    self.session, mapping, tx, asset.id, now=self.now, include_reconciled=False
                )

    def _warn_kept_fields(self) -> None:
        """Warn once the sync is done, since a transaction can still get its currency until then."""
        for tx, label, lock, was_unknown, fields in self._kept_fields:
            if was_unknown and not self.session.get_one(Asset, tx.asset_id).is_unknown:
                fields = [field for field in fields if field != "currency"]
            if not fields:
                continue
            # A split or paired row follows Plaid's date, so keeping only that is the user's edit.
            is_locked = tx.status == "reconciled" or fields != ["date"]
            reason = lock if lock and is_locked else "was edited"
            self.warn(
                f"{label} {reason}; kept its {' and '.join(fields)} although Plaid changed it"
            )

    def _transaction_asset(
        self, data: TransactionData, pa: PlaidAccount | None
    ) -> tuple[Asset, str | None]:
        symbol, supplied = pick_currency_symbol(
            data.iso_currency_code, data.unofficial_currency_code
        )
        if symbol is not None:
            return self._symbol_asset(symbol), None
        if not supplied and pa is not None:
            account_symbol, _ = pick_currency_symbol(
                pa.iso_currency_code, pa.unofficial_currency_code
            )
            if account_symbol is not None:
                return self._symbol_asset(account_symbol), None
            balance_asset = self._balance_asset(pa)
            if balance_asset is not None:
                return balance_asset, None
        label = f"Plaid transaction {data.transaction_id!r}"
        return self._unknown_asset(), _unknown_currency_warning(label)

    def _transaction_metadata(self, data: TransactionData, raw_amount: str) -> dict[str, object]:
        return {
            "plaid_account_id": data.account_id[:128],
            "raw_date": data.date,
            # Kept even when unusable, so null means that Plaid sent no currency at all.
            "iso_currency_code": _code_text(data.iso_currency_code, 16),
            "unofficial_currency_code": _code_text(data.unofficial_currency_code, 32),
            "authorized_date": data.authorized_date,
            "plaid_name": clip(data.name, 200),
            "merchant_name": clip(data.merchant_name, 160),
            "personal_finance_category_primary": clip(data.category_primary, 64),
            "personal_finance_category_detailed": clip(data.category_detailed, 96),
            "payment_channel": clip(data.payment_channel, 32),
            "raw_amount": raw_amount,
        }

    def _import_transaction(self, data: TransactionData) -> PlaidTransaction | None:
        pa = self._plaid_accounts.get(data.account_id)
        if pa is None:
            self.warn(
                f"Skipped Plaid transaction {data.transaction_id!r}: "
                f"account {data.account_id!r} was not returned by Plaid"
            )
            return None
        if self._accounts[pa.account_id].status != "active":
            return None
        asset, warning = self._transaction_asset(data, pa)
        if warning:
            self.warn(warning)
        raw_amount = self.canonical(data.amount, "amount")
        tx = Transaction(
            account_id=pa.account_id,
            parent_transaction_id=None,
            is_split_parent=False,
            date=data.date,
            asset_id=asset.id,
            amount=negate_amount(raw_amount),
            payee=derive_payee(data.merchant_name, data.name),
            note=None,
            category_id=None,
            status="cleared",
            reviewed=False,
            is_transfer=False,
            transfer_transaction_id=None,
            source="plaid",
            deleted_at=None,
            deleted_with_parent=False,
            created_at=self.now,
            updated_at=self.now,
        )
        self.session.add(tx)
        self.session.flush()
        mapping = PlaidTransaction(
            plaid_item_id=self.item.id,
            transaction_id=tx.id,
            external_transaction_id=data.transaction_id,
            imported_asset_id=asset.id,
            created_at=self.now,
            updated_at=self.now,
            **self._transaction_metadata(data, raw_amount),
        )
        self.session.add(mapping)
        self.counts.transactions_added += 1
        return mapping

    def _modify_transaction(self, mapping: PlaidTransaction, data: TransactionData) -> None:
        tx = self.session.get_one(Transaction, mapping.transaction_id)
        if self.session.get_one(Account, tx.account_id).status != "active":
            return
        payee_customized = tx.payee != derive_payee(mapping.merchant_name, mapping.plaid_name)
        in_unknown = self.session.get_one(Asset, tx.asset_id).is_unknown
        asset_customized = tx.asset_id != mapping.imported_asset_id and not in_unknown
        plaid_amount = negate_amount(mapping.raw_amount)
        plaid_date = mapping.raw_date
        plaid_currency = (mapping.iso_currency_code, mapping.unofficial_currency_code)
        raw_amount = self.canonical(data.amount, "amount")
        if _assign(mapping, self._transaction_metadata(data, raw_amount)):
            mapping.updated_at = self.now

        label = f"Plaid transaction {data.transaction_id!r}"
        amount = negate_amount(raw_amount)
        pa = self._plaid_accounts.get(data.account_id) or self._plaid_accounts_by_account.get(
            tx.account_id
        )
        asset, unknown_warning = self._transaction_asset(data, pa)
        currency_changed = plaid_currency != (
            mapping.iso_currency_code,
            mapping.unofficial_currency_code,
        )
        reconciled = tx.status == "reconciled"
        lock = _amount_lock(tx)
        # Each field goes to `updates` (the row follows Plaid) or, when Plaid changed it but
        # the row keeps another value, to `kept`. A deleted row follows the same rules silently,
        # so that restoring it brings back Plaid's latest values.
        updates: dict[str, object] = {}
        kept: list[str] = []
        warnings: list[str] = []
        moved = False

        if lock is None and tx.amount == plaid_amount:
            updates["amount"] = amount
        elif amount not in (plaid_amount, tx.amount):
            kept.append("amount")

        if not in_unknown:
            if asset.is_unknown:
                if lock is None and not asset_customized:
                    warnings.append(f"{label} no longer reports a usable currency; kept its asset")
            elif lock is None and not asset_customized:
                updates["asset_id"] = asset.id
            elif currency_changed and not asset_customized and asset.id != tx.asset_id:
                kept.append("currency")
        if (
            not asset.is_unknown
            and (currency_changed or "asset_id" in updates)
            and _assign(mapping, {"imported_asset_id": asset.id})
        ):
            mapping.updated_at = self.now
        if in_unknown:
            known = self._known_asset(mapping, tx)
            if known is not None:
                moved = give_asset(
                    self.session, mapping, tx, known.id, now=self.now, include_reconciled=False
                )
                if not moved and currency_changed:
                    kept.append("currency")
            elif lock is None and unknown_warning:
                warnings.append(unknown_warning)

        if not reconciled and tx.date == plaid_date:
            updates["date"] = data.date
        elif data.date not in (plaid_date, tx.date):
            kept.append("date")

        if not reconciled and not payee_customized:
            updates["payee"] = derive_payee(data.merchant_name, data.name)

        if updates.get("date", tx.date) != tx.date:
            for child in split_children(self.session, tx):
                child.date = data.date
                child.updated_at = self.now
        if _assign(tx, updates):
            tx.updated_at = self.now
            moved = True
        if tx.deleted_at is None:
            if kept:
                self._kept_fields.append((tx, label, lock, in_unknown, kept))
            self.counts.transactions_modified += moved
            for warning in warnings:
                self.warn(warning)

    def _remove_transaction(self, mapping: PlaidTransaction) -> None:
        tx = self.session.get_one(Transaction, mapping.transaction_id)
        if tx.deleted_at is not None:
            return
        if self.session.get_one(Account, tx.account_id).status != "active":
            return
        if tx.status == "reconciled":
            self.warn(
                f"Plaid removed transaction {mapping.external_transaction_id!r}, "
                "but it is reconciled and was kept"
            )
            return
        self.session.flush()
        children = load_active_children(self.session, tx.id) if tx.is_split_parent else []
        counterparts = load_transfer_counterparts(self.session, [tx, *children])
        apply_soft_delete(tx, children, counterparts, now=self.now)
        self.counts.transactions_removed += 1

    def _apply_transactions(self, fetched: FetchedItem) -> None:
        external_ids = [t.transaction_id for t in (*fetched.added, *fetched.modified)]
        external_ids.extend(fetched.removed)
        mappings = {
            m.external_transaction_id: m
            for m in self.session.scalars(
                select(PlaidTransaction).where(
                    PlaidTransaction.plaid_item_id == self.item.id,
                    PlaidTransaction.external_transaction_id.in_(external_ids),
                )
            )
        }
        for data in (*fetched.added, *fetched.modified):
            if data.pending:
                self.counts.transactions_skipped_pending += 1
                continue
            existing = mappings.get(data.transaction_id)
            if existing is None:
                created = self._import_transaction(data)
                if created is not None:
                    mappings[data.transaction_id] = created
            else:
                self._modify_transaction(existing, data)
        for external_id in fetched.removed:
            removed = mappings.get(external_id)
            if removed is not None:
                self._remove_transaction(removed)

    # -- orchestration -----------------------------------------------------

    def apply(self, fetched: FetchedItem) -> None:
        self._load(fetched)
        if fetched.item_meta is not None:
            meta = fetched.item_meta
            _assign(
                self.item,
                {
                    "products_json": json.dumps(meta.products),
                    "available_products_json": json.dumps(meta.available_products),
                },
            )
            if self.item.institution_id is None and meta.institution_id:
                self.item.institution_id = clip(meta.institution_id, 128)

        for data in fetched.accounts:
            self._upsert_account(data)

        holdings_by_account: dict[str, list[HoldingData]] = {}
        for entry in fetched.holdings or []:
            holdings_by_account.setdefault(entry.account_id, []).append(entry)
        for data in fetched.accounts:
            pa = self._plaid_accounts[data.account_id]
            account = self._accounts[pa.account_id]
            if account.status != "active":
                continue
            if data.type == "investment" and fetched.holdings is not None:
                positions = holdings_by_account.get(data.account_id, [])
                self._sync_positions(pa, account, positions, fetched.securities)
            elif data.type == "investment" and self._has_synced_positions(pa):
                # Recording the balance on top of the positions would count the account twice.
                if fetched.investments_refused:
                    self.warn(
                        f"Plaid account {pa.plaid_name!r} kept its previously synced positions"
                    )
            else:
                if (
                    data.type == "investment"
                    and fetched.investments_refused
                    and data.current is not None
                ):
                    self.warn(
                        f"Plaid account {pa.plaid_name!r} recorded its reported balance "
                        "instead of positions"
                    )
                self._sync_balance(pa, account, data)
        self._sync_rates()

        if fetched.next_cursor is not None:
            self._apply_transactions(fetched)
            self.item.transactions_cursor = fetched.next_cursor
        self._settle_unknown_transactions()
        self._warn_kept_fields()

        self.item.status = "active"
        self.item.error_code = None
        self.item.error_message = None
        self.item.last_synced_at = self.now
        self.item.updated_at = self.now


def _amount_lock(tx: Transaction) -> str | None:
    """Why a transaction must keep its amount and asset whatever Plaid says, if it must."""
    if tx.status == "reconciled":
        return "is reconciled"
    if tx.is_split_parent:
        return "is a split"
    return "is a paired transfer" if tx.transfer_transaction_id is not None else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _currency_codes(source: AccountData | SecurityData | HoldingData) -> dict[str, object]:
    return {
        "iso_currency_code": clip(_text(source.iso_currency_code), 16),
        "unofficial_currency_code": clip(_text(source.unofficial_currency_code), 32),
    }


def _code_text(value: object, max_length: int) -> str | None:
    return None if value is None else clip(str(value), max_length)


def _security_label(security_id: str, security: SecurityData | None) -> str:
    if security is not None:
        return clip(security.name, 120) or clip(security.ticker_symbol, 32) or security_id
    return security_id


def _unknown_currency_warning(label: str) -> str:
    return f"{label} has no usable currency code; recorded in Unknown Currency"


def _kept_asset_warning(label: str, asset: Asset) -> str:
    return f"{label} no longer reports a usable currency; kept {asset.name}"


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


class ItemDisconnectedError(ConflictError):
    """The item is disconnected, so nothing may be written for it."""

    def __init__(self, item: PlaidItem) -> None:
        super().__init__(f"Plaid item {item.id} is disconnected")


@contextmanager
def item_commit(
    session: Session, item: PlaidItem, *, actor: str, reason: str, metadata: dict[str, Any]
) -> Iterator[None]:
    """A `ledger_commit` that first re-reads everything and refuses a disconnected item.

    Holding SQLite's write lock makes the check final. Rows loaded before a slow Plaid call may
    be stale, so they are expired too. Refusing rolls back, leaving no ledger commit.
    """
    with ledger_commit(session, actor=actor, reason=reason, metadata=metadata):
        session.expire_all()
        if item.status == "disconnected":
            raise ItemDisconnectedError(item)
        yield


def sync_result(
    item: PlaidItem,
    status: str,
    *,
    synced_at: str | None = None,
    counts: SyncCounts | None = None,
    warnings: list[str] | None = None,
    error: tuple[str, str] | None = None,
) -> PlaidSyncItemResultOut:
    """`error` is the (code, message) of a failure that was not recorded on the item."""
    tallies = counts or SyncCounts()
    error_code, error_message = error or (item.error_code, item.error_message)
    return PlaidSyncItemResultOut.model_validate(
        {
            "item_id": item.id,
            "external_item_id": item.external_item_id,
            "status": status,
            "synced_at": synced_at,
            **asdict(tallies),
            "warnings": warnings or [],
            "error_code": error_code if status != "ok" else None,
            "error_message": error_message if status != "ok" else None,
        }
    )


def _record_failure(
    session: Session, item: PlaidItem, exc: PlaidApiError, *, reason: str, warnings: list[str]
) -> PlaidSyncItemResultOut:
    status = "login_required" if exc.login_required else "error"
    now = utc_now_iso()
    with item_commit(
        session,
        item,
        actor=SYNC_ACTOR,
        reason=reason,
        metadata={"entity": "plaid_item", "plaid_item_id": item.id, "sync": "failed"},
    ):
        item.status = status
        item.error_code = exc.error_code
        item.error_message = exc.error_message
        item.last_sync_error_at = now
        item.updated_at = now
    return sync_result(item, status, warnings=warnings)


def _sync_connected_item(
    session: Session,
    client: PlaidClient,
    item: PlaidItem,
    access_token: str,
    *,
    refresh_balances: bool,
    reason: str,
) -> PlaidSyncItemResultOut:
    warnings: list[str] = []
    try:
        fetched = fetch_item(
            client,
            access_token,
            stored_products=json.loads(item.products_json),
            cursor=item.transactions_cursor,
            refresh_balances=refresh_balances,
        )
        warnings = fetched.warnings
        synced_at = utc_now_iso()
        with item_commit(
            session,
            item,
            actor=SYNC_ACTOR,
            reason=reason,
            metadata={"entity": "plaid_item", "plaid_item_id": item.id, "sync": "ok"},
        ):
            applier = _SyncApplier(session, item, synced_at, fetched.warnings)
            applier.apply(fetched)
    except PlaidApiError as exc:
        return _record_failure(session, item, exc, reason=reason, warnings=warnings)
    return sync_result(
        item, "ok", synced_at=synced_at, counts=applier.counts, warnings=applier.warnings
    )


def run_item_sync(
    session: Session,
    settings: Settings,
    client: PlaidClient,
    item: PlaidItem,
    *,
    refresh_balances: bool,
    reason: str,
) -> PlaidSyncItemResultOut:
    """Sync one item. Upstream failures are recorded on the item and returned, never raised.

    Returns `skipped`, having written nothing, when the item is or becomes disconnected.
    """
    session.refresh(item)
    if item.status == "disconnected" or item.access_token_encrypted is None:
        return sync_result(item, "skipped")
    access_token = decrypt_access_token(settings, item.access_token_encrypted)
    try:
        return _sync_connected_item(
            session,
            client,
            item,
            access_token,
            refresh_balances=refresh_balances,
            reason=reason,
        )
    except ItemDisconnectedError:
        return sync_result(item, "skipped")
