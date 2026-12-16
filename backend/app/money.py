"""Integer minor-unit (cents) monetary math helpers."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def decimal_to_cents(raw: str | int | float | Decimal) -> int:
    """Convert a decimal dollar string or number into signed integer cents."""
    try:
        dec = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary amount: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary amount: {raw!r}")
    cents = (dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def cents_to_decimal_str(cents: int) -> str:
    """Format signed integer cents as a 2-decimal string without currency symbols."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole}.{frac:02d}"
