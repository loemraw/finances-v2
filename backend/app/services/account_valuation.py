"""Value accounts in the base asset at the latest rates, reporting whatever has no rate."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, localcontext

from sqlalchemy.orm import Session

from ..money import MAX_DECIMAL_RAW_LENGTH
from ..schemas import (
    AccountOut,
    AccountsValuationOut,
    AccountValuationOut,
    EffectiveAssetRateOut,
    HoldingOut,
    HoldingValuationOut,
    InstitutionValuationOut,
    ValuationTotalOut,
)
from .accounts import list_accounts
from .asset_rates import list_effective_asset_rates, resolve_quote_asset
from .fund_evaluation import Basket, merge, value


def value_accounts(session: Session, *, include_archived: bool = False) -> AccountsValuationOut:
    # A connection savepoint makes every read see the same data, as in fund evaluation.
    with session.connection().begin_nested():
        quote_asset_id, _ = resolve_quote_asset(session, None)
        latest = {r.asset_id: r for r in list_effective_asset_rates(session)}
        accounts = list_accounts(session, include_archived=include_archived)

    rates = {
        (asset_id, quote_asset_id): Decimal(r.rate)
        for asset_id, r in latest.items()
        if r.rate is not None
    }

    def total(items: Iterable[HoldingOut]) -> ValuationTotalOut:
        basket: Basket = {}
        missing: set[int] = set()
        unknown: set[int] = set()
        for item in items:
            quantity = Decimal(item.quantity)
            if not quantity:
                continue
            # Collected per holding, so opposite quantities cannot hide a missing rate.
            if item.asset.is_unknown:
                unknown.add(item.asset.id)
            elif (item.asset.id, quote_asset_id) not in rates:
                missing.add(item.asset.id)
            else:
                merge(basket, {item.asset.id: quantity})
        return ValuationTotalOut(
            valued_total=value(basket, quote_asset_id, quote_asset_id, rates).valued_total,
            is_valuation_complete=not missing and not unknown,
            missing_rate_asset_ids=sorted(missing),
            unknown_asset_ids=sorted(unknown),
        )

    def value_holding(item: HoldingOut) -> HoldingValuationOut:
        rate: EffectiveAssetRateOut | None = latest.get(item.asset.id)
        valued = total([item])
        return HoldingValuationOut(
            holding_id=item.id,
            asset_id=item.asset.id,
            rate=rate.rate if rate else None,
            rate_as_of=rate.as_of if rate else None,
            value=valued.valued_total if valued.is_valuation_complete else None,
        )

    def value_account(account: AccountOut) -> AccountValuationOut:
        holdings = [value_holding(h) for h in account.holdings]
        dates = [h.as_of for h in account.holdings] + [h.rate_as_of for h in holdings]
        return AccountValuationOut(
            account_id=account.id,
            as_of=max((d for d in dates if d is not None), default=None),
            holdings=holdings,
            **total(account.holdings).model_dump(),
        )

    active = [a for a in accounts if a.status == "active"]
    # Named banks in alphabetical order, then accounts without one.
    institutions = sorted(
        {a.institution_name for a in active},
        key=lambda name: (name is None, (name or "").casefold(), name or ""),
    )
    with localcontext() as ctx:
        # Wide enough to add any number of 38-digit quantities exactly.
        ctx.prec = MAX_DECIMAL_RAW_LENGTH * 4
        return AccountsValuationOut(
            quote_asset_id=quote_asset_id,
            institutions=[
                InstitutionValuationOut(
                    institution_name=name,
                    **total(
                        h for a in active if a.institution_name == name for h in a.holdings
                    ).model_dump(),
                )
                for name in institutions
            ],
            accounts=[value_account(a) for a in accounts],
            **total(h for a in active for h in a.holdings).model_dump(),
        )
