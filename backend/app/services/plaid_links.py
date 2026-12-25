"""What a Plaid connection owns: its accounts' holdings and the transactions that follow them.

Kept free of the other services so both manual account edits and the Plaid sync can use it.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import (
    Asset,
    Holding,
    PlaidAccount,
    PlaidHolding,
    PlaidItem,
    PlaidSecurity,
    PlaidTransaction,
    Transaction,
)
from ..validation import normalize_optional_symbol
from .errors import ConflictError

BALANCE_KEY = "__balance__"
SECURITY_KEY_PREFIX = "security:"
CURRENCY_TICKER_PREFIX = "CUR:"


def pick_currency_symbol(iso: object, unofficial: object) -> tuple[str | None, bool]:
    """Return (normalized symbol or None, whether Plaid supplied any non-blank code).

    ISO wins when non-blank; an un-normalizable code yields no symbol rather than falling back.
    """
    raw = iso if isinstance(iso, str) and iso.strip() else None
    if raw is None and iso is not None and not isinstance(iso, str):
        return None, True
    if raw is None:
        raw = unofficial if isinstance(unofficial, str) and unofficial.strip() else None
        if raw is None and unofficial is not None and not isinstance(unofficial, str):
            return None, True
    if raw is None:
        return None, False
    try:
        return normalize_optional_symbol(raw), True
    except ValueError:
        return None, True


def is_currency_ticker(ticker: str | None) -> bool:
    return (ticker or "").strip().upper().startswith(CURRENCY_TICKER_PREFIX)


def ticker_asset_symbol(ticker: str | None) -> str | None:
    """The asset symbol a ticker stands for, without any "CUR:" prefix, or None if unusable."""
    raw = (ticker or "").strip()
    if is_currency_ticker(raw):
        raw = raw[len(CURRENCY_TICKER_PREFIX) :]
    try:
        return normalize_optional_symbol(raw)
    except ValueError:
        return None


def security_symbol(
    ticker: str | None, plaid_type: str | None, iso: object, unofficial: object
) -> str | None:
    """The symbol that identifies a security: its ticker, else a cash position's currency."""
    symbol = ticker_asset_symbol(ticker)
    if symbol is None and plaid_type == "cash":
        symbol, _ = pick_currency_symbol(iso, unofficial)
    return symbol


def is_unidentified_cash(security: PlaidSecurity) -> bool:
    """Whether Plaid's latest data for a cash security has neither a ticker nor a currency."""
    return security.plaid_type == "cash" and (
        security_symbol(
            security.ticker_symbol,
            security.plaid_type,
            security.iso_currency_code,
            security.unofficial_currency_code,
        )
        is None
    )


def holding_currency(security: PlaidSecurity, iso: object, unofficial: object) -> str | None:
    """The currency a holding gives its cash security, which Plaid never identified itself.

    A security that lost its ticker or currency keeps its asset instead: units of a money market
    fund must not turn into dollars.
    """
    if not is_unidentified_cash(security) or security.asset_id not in (None, security.own_asset_id):
        return None
    symbol, _ = pick_currency_symbol(iso, unofficial)
    return symbol


def _connected_plaid_account(session: Session, account_id: int) -> PlaidAccount | None:
    return session.scalars(
        select(PlaidAccount)
        .join(PlaidItem, PlaidItem.id == PlaidAccount.plaid_item_id)
        .where(PlaidAccount.account_id == account_id, PlaidItem.status != "disconnected")
        .execution_options(populate_existing=True)
    ).one_or_none()


def require_not_plaid_owned(session: Session, account_id: int) -> None:
    """Plaid alone adds holdings and records quantities on an account it is connected to."""
    if _connected_plaid_account(session, account_id) is not None:
        raise ConflictError(
            f"Account {account_id} is connected to Plaid, which keeps its holdings up to date"
        )


def _is_users_to_identify(
    session: Session, plaid_account: PlaidAccount, link: PlaidHolding, holding: Holding
) -> bool:
    if holding.asset_id != link.imported_asset_id:
        return True
    if link.external_key == BALANCE_KEY:
        symbol, _ = pick_currency_symbol(
            plaid_account.iso_currency_code, plaid_account.unofficial_currency_code
        )
        return symbol is None or session.get_one(Asset, link.imported_asset_id).is_unknown
    security = session.scalars(
        select(PlaidSecurity).where(
            PlaidSecurity.external_security_id
            == link.external_key.removeprefix(SECURITY_KEY_PREFIX)
        )
    ).one()
    if link.imported_asset_id == security.own_asset_id:
        return True
    return is_unidentified_cash(security) and not holding_currency(
        security, link.iso_currency_code, link.unofficial_currency_code
    )


def change_holding_asset(session: Session, holding: Holding, asset: Asset, *, now: str) -> None:
    """Apply the user's asset choice inside the caller's ledger_commit.

    On a connected account only a holding Plaid could not identify when it got its asset, or one
    the user already chose, can change. If Plaid entries share the holding, that must be true of
    all of them, because the change applies to every entry's quantity.
    """
    session.refresh(holding)
    plaid_account = _connected_plaid_account(session, holding.account_id)
    if plaid_account is None:
        holding.asset_id = asset.id
        return
    links = session.scalars(
        select(PlaidHolding)
        .where(PlaidHolding.holding_id == holding.id)
        .execution_options(populate_existing=True)
    ).all()
    if not links or not all(
        _is_users_to_identify(session, plaid_account, link, holding) for link in links
    ):
        raise ConflictError(
            f"Plaid identified the asset of holding {holding.id}, so it cannot be changed "
            "while the account is connected"
        )
    holding.asset_id = asset.id
    if not asset.is_unknown and any(link.external_key == BALANCE_KEY for link in links):
        move_currencyless_transactions(
            session, plaid_account, asset.id, now=now, include_reconciled=True
        )


def split_children(session: Session, tx: Transaction) -> Sequence[Transaction]:
    """The split children that share tx's fate: its active ones, or those deleted with it."""
    if not tx.is_split_parent:
        return []
    session.flush()
    return session.scalars(
        select(Transaction)
        .where(
            Transaction.parent_transaction_id == tx.id,
            or_(Transaction.deleted_at.is_(None), Transaction.deleted_with_parent.is_(True)),
        )
        .execution_options(populate_existing=True)
    ).all()


def give_asset(
    session: Session,
    mapping: PlaidTransaction,
    tx: Transaction,
    asset_id: int,
    *,
    now: str,
    include_reconciled: bool,
) -> bool:
    """Set the asset of a Plaid transaction and its split children, unless it must stay.

    Paired transfers and split parents with a paired child must keep matching their
    counterparts, and only the user's own choice changes a reconciled transaction.
    """
    if tx.status == "reconciled" and not include_reconciled:
        return False
    rows = (tx, *split_children(session, tx))
    if any(row.transfer_transaction_id is not None for row in rows):
        return False
    for row in rows:
        row.asset_id = asset_id
        row.updated_at = now
    mapping.imported_asset_id = asset_id
    mapping.updated_at = now
    return True


def move_currencyless_transactions(
    session: Session,
    plaid_account: PlaidAccount,
    asset_id: int,
    *,
    now: str,
    include_reconciled: bool,
) -> None:
    """Give the account's transactions that Plaid sent without a currency its balance's asset.

    Skips transactions whose asset or account the user changed; Unknown Currency is never the
    user's choice. Deleted ones move too, so that restoring them brings back the right asset.
    """
    session.flush()
    rows = session.execute(
        select(PlaidTransaction, Transaction)
        .join(Transaction, Transaction.id == PlaidTransaction.transaction_id)
        .join(Asset, Asset.id == Transaction.asset_id)
        .where(
            PlaidTransaction.plaid_item_id == plaid_account.plaid_item_id,
            PlaidTransaction.plaid_account_id == plaid_account.external_account_id,
            PlaidTransaction.iso_currency_code.is_(None),
            PlaidTransaction.unofficial_currency_code.is_(None),
            or_(
                PlaidTransaction.imported_asset_id == Transaction.asset_id,
                Asset.is_unknown.is_(True),
            ),
            Transaction.account_id == plaid_account.account_id,
            Transaction.asset_id != asset_id,
        )
        .execution_options(populate_existing=True)
    ).all()
    for mapping, tx in rows:
        give_asset(session, mapping, tx, asset_id, now=now, include_reconciled=include_reconciled)
