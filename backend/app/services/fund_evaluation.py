"""Partition exact quantities first. Only the final display pass consults asset rates."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import schemas as s
from ..models import (
    Account,
    AllocationEdge,
    AllocationPool,
    Asset,
    AssetRate,
    Fund,
    FundExcludedAccount,
    Holding,
    HoldingSnapshot,
)
from ..money import MAX_DECIMAL_FRACTIONAL_DIGITS
from ..validation import normalize_utc_timestamp
from .accounts import load_asset
from .errors import DomainValidationError
from .funds import list_nodes, pool_order
from .system import get_base_asset_id

type Basket = dict[int, Decimal]
type Rates = dict[tuple[int, int], Decimal]
ZERO = Decimal(0)
UNIT = Decimal("1e-18")


def canonical(value: Decimal) -> str:
    if not value:
        return "0"
    raw = format(value, "f")
    return raw.rstrip("0").rstrip(".") if "." in raw else raw


def holdings(basket: Basket) -> dict[int, str]:
    return {asset: canonical(qty) for asset, qty in basket.items() if qty}


def merge(target: Basket, incoming: Basket) -> None:
    for asset, qty in incoming.items():
        target[asset] = target.get(asset, ZERO) + qty


def partition(
    basket: Basket, edges: list[AllocationEdge]
) -> tuple[dict[int, Basket], Basket, dict[int, Decimal]]:
    residual = basket.copy()
    sent: dict[int, Basket] = {}
    shortages: dict[int, Decimal] = {}
    remainder = None
    last_percent = None
    total = ZERO
    for edge in sorted(edges, key=lambda e: e.priority or 0):
        transfer: Basket = {}
        sent[edge.id] = transfer
        if edge.rule_kind == "remainder":
            remainder = edge.id
        elif edge.percent is not None:
            pct = Decimal(edge.percent)
            total += pct
            last_percent = edge.id
            for asset, qty in basket.items():
                # Keep guard digits until the single rounding step, even for wide balances.
                with localcontext() as ctx:
                    ctx.prec = max(
                        ctx.prec, len(qty.as_tuple().digits) + len(pct.as_tuple().digits) + 20
                    )
                    share = (qty * pct / 100).quantize(UNIT, rounding=ROUND_HALF_UP)
                transfer[asset] = share
                residual[asset] -= share
        else:
            assert edge.asset_id is not None
            asset = edge.asset_id
            available = residual.get(asset, ZERO)
            if edge.quantity is None:
                transfer[asset] = residual.pop(asset, ZERO)
            else:
                claim = Decimal(edge.quantity)
                taken = min(claim, max(ZERO, available))
                transfer[asset] = taken
                residual[asset] = available - taken
                if taken < claim:
                    with localcontext() as ctx:
                        ctx.prec = max(
                            ctx.prec, claim.adjusted() + MAX_DECIMAL_FRACTIONAL_DIGITS + 1
                        )
                        shortages[edge.id] = claim - taken
    if remainder is not None:
        sent[remainder] = residual
        residual = {}
    elif last_percent is not None and total == 100:
        merge(sent[last_percent], residual)
        residual = {}
    return sent, residual, shortages


def _accounts(db: Session, cutoff: str | None) -> dict[int, Basket]:
    ids = (
        select(Account.id)
        .where(
            Account.status == "active", Account.id.not_in(select(FundExcludedAccount.account_id))
        )
        .order_by(Account.id)
    )
    result: dict[int, Basket] = {key: {} for key in db.scalars(ids)}
    quantity = (
        Holding.quantity
        if cutoff is None
        else (
            select(HoldingSnapshot.quantity)
            .where(HoldingSnapshot.holding_id == Holding.id, HoldingSnapshot.as_of <= cutoff)
            .order_by(HoldingSnapshot.as_of.desc(), HoldingSnapshot.id.desc())
            .limit(1)
            .scalar_subquery()
        )
    )
    stmt = select(Holding.account_id, Holding.asset_id, quantity).where(Holding.account_id.in_(ids))
    for account, asset, raw in db.execute(stmt):
        if raw and raw != "0":
            result[account][asset] = Decimal(raw)
    return result


def _rates(db: Session, cutoff: str | None, quote: int, base: int | None) -> Rates:
    targets = [quote] if base is None or base == quote else [quote, base]
    recency = (
        func.row_number()
        .over(
            partition_by=(AssetRate.asset_id, AssetRate.quote_asset_id),
            order_by=(AssetRate.as_of.desc(), AssetRate.id.desc()),
        )
        .label("recency")
    )
    ranked = select(AssetRate.id, recency).where(AssetRate.quote_asset_id.in_(targets))
    if cutoff is not None:
        ranked = ranked.where(AssetRate.as_of <= cutoff)
    ranked_sub = ranked.subquery()
    stmt = (
        select(AssetRate)
        .join(ranked_sub, ranked_sub.c.id == AssetRate.id)
        .where(ranked_sub.c.recency == 1)
    )
    return {(r.asset_id, r.quote_asset_id): Decimal(r.rate) for r in db.scalars(stmt)}


def resolve_rate(asset: int, quote: int, base: int | None, rates: Rates) -> Decimal | None:
    if asset == quote:
        return Decimal(1)
    if (asset, quote) in rates:
        return rates[asset, quote]
    if base is None:
        return None
    numerator = Decimal(1) if asset == base else rates.get((asset, base))
    denominator = rates.get((quote, base), ZERO)
    if numerator is None or denominator <= 0:
        return None
    return numerator / denominator


def value(
    basket: Basket,
    quote: int,
    base: int | None,
    rates: Rates,
    unknown_assets: frozenset[int] = frozenset(),
) -> s.BasketOut:
    total = ZERO
    missing: list[int] = []
    unknown: list[int] = []
    for asset, qty in basket.items():
        if not qty:
            continue
        if asset in unknown_assets:
            unknown.append(asset)
            continue
        rate = resolve_rate(asset, quote, base, rates)
        if rate is None:
            missing.append(asset)
        else:
            # Preserve every product digit and the full span of the running sum.
            with localcontext() as ctx:
                ctx.prec = max(ctx.prec, len(qty.as_tuple().digits) + len(rate.as_tuple().digits))
                product = qty * rate
                highest = max(total.adjusted(), product.adjusted())
                lowest = min(
                    total.adjusted() - len(total.as_tuple().digits),
                    product.adjusted() - len(product.as_tuple().digits),
                )
                ctx.prec = max(ctx.prec, highest - lowest + 1)
                total += product
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, total.adjusted() + MAX_DECIMAL_FRACTIONAL_DIGITS + 2)
        rounded = total.quantize(UNIT, rounding=ROUND_HALF_UP)
    return s.BasketOut(
        holdings=holdings(basket),
        valued_total=canonical(rounded),
        missing_rate_asset_ids=sorted(missing),
        unknown_asset_ids=sorted(unknown),
        is_valuation_complete=not missing and not unknown,
    )


def evaluate(
    db: Session, as_of: str | None, quote_asset_id: int | None
) -> s.FundGraphEvaluationOut:
    # SQLite legacy mode does not BEGIN for SELECT. A connection savepoint pins
    # the snapshot and leaves any caller-owned transaction and pending ORM state alone.
    with db.connection().begin_nested():
        return _evaluate_snapshot(db, as_of, quote_asset_id)


def _evaluate_snapshot(
    db: Session, as_of: str | None, quote_asset_id: int | None
) -> s.FundGraphEvaluationOut:
    try:
        cutoff = normalize_utc_timestamp(as_of, field="as_of") if as_of is not None else None
    except ValueError as exc:
        raise DomainValidationError(str(exc)) from exc
    try:
        base: int | None = get_base_asset_id(db)
    except DomainValidationError:
        if quote_asset_id is None:
            raise
        base = None
    quote = base if quote_asset_id is None else quote_asset_id
    assert quote is not None
    load_asset(
        db,
        quote,
        allow_unknown=False,
        unknown_error="quote_asset_id cannot be the system unknown placeholder asset",
    )
    unknown_assets = frozenset(db.scalars(select(Asset.id).where(Asset.is_unknown.is_(True))))
    accounts = _accounts(db, cutoff)
    pools: dict[int, Basket] = {p.id: {} for p in list_nodes(db, AllocationPool)}
    funds: dict[int, Basket] = {f.id: {} for f in list_nodes(db, Fund)}
    edges = list(db.scalars(select(AllocationEdge).order_by(AllocationEdge.id)))
    outgoing: dict[tuple[int | None, int | None], list[AllocationEdge]] = defaultdict(list)
    for edge in edges:
        outgoing[edge.source_account_id, edge.source_pool_id].append(edge)
    unallocated: Basket = {}
    sources = []
    transfers: dict[int, Basket] = {}
    shortages: dict[int, Decimal] = {}

    def route(account: int | None, pool: int | None, basket: Basket) -> None:
        rules = outgoing[account, pool]
        sent, residual, short = partition(basket, rules)
        transfers.update(sent)
        shortages.update(short)
        for edge in rules:
            if edge.target_pool_id is not None:
                target = pools[edge.target_pool_id]
            else:
                assert edge.target_fund_id is not None
                target = funds[edge.target_fund_id]
            merge(target, sent[edge.id])
        if any(residual.values()):
            merge(unallocated, residual)
            sources.append(
                s.UnallocatedSourceOut(
                    source_account_id=account, source_pool_id=pool, holdings=holdings(residual)
                )
            )

    with localcontext(prec=38) as ctx:
        # Sums may span 38 integer digits and 18 fractional digits plus carry.
        widest = max((q.adjusted() + 1 for b in accounts.values() for q in b.values()), default=0)
        ctx.prec = max(
            ctx.prec, widest + MAX_DECIMAL_FRACTIONAL_DIGITS + len(str(len(accounts))) + 1
        )
        for key, basket in accounts.items():
            route(key, None, basket)
        for key in pool_order(pools, edges):
            route(None, key, pools[key])

    rates = _rates(db, cutoff, quote, base)

    def nodes(items: dict[int, Basket]) -> list[s.EvaluatedNodeOut]:
        return [
            s.EvaluatedNodeOut(id=key, **value(b, quote, base, rates, unknown_assets).model_dump())
            for key, b in items.items()
        ]

    with localcontext(prec=38):
        return s.FundGraphEvaluationOut(
            quote_asset_id=quote,
            accounts=nodes(accounts),
            pools=nodes(pools),
            funds=nodes(funds),
            edges=[
                s.EvaluatedEdgeOut(
                    id=e.id,
                    shortfall_quantity=canonical(shortages[e.id]) if e.id in shortages else None,
                    **value(transfers[e.id], quote, base, rates, unknown_assets).model_dump(),
                )
                for e in edges
            ],
            unallocated=s.UnallocatedOut(
                sources=sources,
                **value(unallocated, quote, base, rates, unknown_assets).model_dump(),
            ),
            warnings=[
                s.AllocationWarningOut(code="fixed_claim_shortfall", edge_id=key)
                for key in shortages
            ],
        )
