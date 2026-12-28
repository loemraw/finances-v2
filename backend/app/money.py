"""Exact decimal numbers as text. No amount ever becomes a float."""

from __future__ import annotations

from decimal import Context, Decimal, InvalidOperation

MAX_DECIMAL_RAW_LENGTH = 80
MAX_DECIMAL_FRACTIONAL_DIGITS = 18
MAX_DECIMAL_TOTAL_DIGITS = 38
# How the pages write money in these. Anything else has its name after the number.
_SYMBOLS = {
    **{"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹", "CNY": "CN¥", "KRW": "₩"},
    **{"CAD": "CA$", "AUD": "A$", "NZD": "NZ$", "HKD": "HK$", "MXN": "MX$", "BRL": "R$"},
}
_WITHOUT_CENTS = {"JPY", "KRW"}
_EXACT = Context(prec=1000)  # Python's own rounds to 28 digits.


def _canonicalize_decimal(raw: object, *, field: str, allow_negative: bool) -> str:
    """Parse and canonicalize an exact fixed-point decimal string.

    Enforces:
      - strict string input (rejects int, float, bool, None)
      - finite decimal without underscores or excessive raw length
      - at most 18 fractional digits and 38 total digits in canonical form
      - plain fixed-point output (no scientific notation), no trailing fractional zeros,
        and `-0` collapsed to `"0"` (or rejected when negatives are not allowed).
    """
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a decimal string")

    trimmed = raw.strip()
    if not trimmed:
        raise ValueError(f"{field} must not be blank")
    if len(trimmed) > MAX_DECIMAL_RAW_LENGTH:
        raise ValueError(f"{field} exceeds maximum length of {MAX_DECIMAL_RAW_LENGTH} characters")
    if "_" in trimmed:
        raise ValueError(f"{field} must not contain underscores")

    try:
        dec = Decimal(trimmed)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal {field}: {raw!r}") from exc

    if not dec.is_finite():
        raise ValueError(f"Non-finite decimal {field}: {raw!r}")
    if not allow_negative and dec.is_signed():
        raise ValueError(f"{field} must not be negative")

    if dec == 0:
        return "0"

    dec_tuple = dec.as_tuple()
    sign = dec_tuple.sign
    digits = list(dec_tuple.digits)
    exp = dec_tuple.exponent
    if not isinstance(exp, int):  # pragma: no cover - guarded by dec.is_finite()
        raise ValueError(f"Non-finite decimal {field}: {raw!r}")

    # Strip leading zeros (e.g. "005.25") without relying on context precision.
    start = 0
    while start < len(digits) and digits[start] == 0:
        start += 1
    digits = digits[start:]

    # Strip trailing zeros and adjust exponent accordingly.
    while digits and digits[-1] == 0:
        digits.pop()
        exp += 1

    if not digits:  # pragma: no cover - guarded by dec == 0
        return "0"

    n = len(digits)
    if exp >= 0:
        frac_digits = 0
        total_digits = n + exp
    else:
        frac_digits = -exp
        int_digits = max(0, n + exp)
        total_digits = int_digits + frac_digits

    if frac_digits > MAX_DECIMAL_FRACTIONAL_DIGITS:
        raise ValueError(
            f"{field} must have at most {MAX_DECIMAL_FRACTIONAL_DIGITS} fractional digits"
        )
    if total_digits > MAX_DECIMAL_TOTAL_DIGITS:
        raise ValueError(f"{field} must have at most {MAX_DECIMAL_TOTAL_DIGITS} total digits")

    digit_str = "".join(str(d) for d in digits)
    prefix = "-" if sign else ""
    if exp >= 0:
        return f"{prefix}{digit_str}{'0' * exp}"

    split = n + exp
    if split > 0:
        return f"{prefix}{digit_str[:split]}.{digit_str[split:]}"
    return f"{prefix}0.{'0' * (-split)}{digit_str}"


def canonicalize_quantity(raw: object, *, field: str = "quantity") -> str:
    """Canonicalize a signed exact decimal quantity string."""
    return _canonicalize_decimal(raw, field=field, allow_negative=True)


def canonicalize_rate(raw: object, *, field: str = "rate") -> str:
    """Canonicalize a non-negative exact decimal rate string (rejects any `-`, even `-0`)."""
    return _canonicalize_decimal(raw, field=field, allow_negative=False)


def plain(number: Decimal) -> str:
    """A number from a report with every digit it has: no exponent, and no zeros at the end."""
    text = f"{number:f}"
    if "." in text:
        text = text.rstrip("0").removesuffix(".")
    return "0" if number == 0 else text


def difference(number: Decimal, other: Decimal) -> Decimal:
    """What's left of a number without another one, with every digit."""
    return _EXACT.subtract(number, other)


def grouped(number: Decimal, decimals: int) -> str:
    """For people: with commas between the thousands, and at least so many decimals."""
    whole, _, fraction = plain(number).partition(".")
    fraction = fraction.ljust(decimals, "0")
    sign = "-" if whole.startswith("-") else ""
    return f"{sign}{int(whole.lstrip('-')):,}" + (f".{fraction}" if fraction else "")


def money_decimals(asset: str, fallback: int) -> int:
    """The currency's usual decimals, or the caller's choice for other assets."""
    if asset in _WITHOUT_CENTS:
        return 0
    return 2 if asset in _SYMBOLS else fallback


def money_text(number: Decimal, asset: str) -> str:
    """For people, as on the pages: $1,700.00, or 5 VTI. No digit is lost."""
    symbol = _SYMBOLS.get(asset)
    text = grouped(number.copy_abs(), money_decimals(asset, 0))
    sign = "\N{MINUS SIGN}" if number < 0 else ""
    return f"{sign}{text} {asset}" if symbol is None else f"{sign}{symbol}{text}"
