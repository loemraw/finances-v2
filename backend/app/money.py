"""Integer minor-unit (cents) monetary math and exact decimal amount/quantity/rate helpers."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

MAX_DECIMAL_RAW_LENGTH = 80
MAX_DECIMAL_FRACTIONAL_DIGITS = 18
MAX_DECIMAL_TOTAL_DIGITS = 38
DECIMAL_SCALE: int = 10**MAX_DECIMAL_FRACTIONAL_DIGITS
_POW10: tuple[int, ...] = tuple(int(10**i) for i in range(MAX_DECIMAL_FRACTIONAL_DIGITS + 1))


def decimal_to_cents(raw: str | int | float | Decimal) -> int:
    """Convert a decimal dollar string or number into signed integer cents."""
    try:
        dec = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary amount: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary amount: {raw!r}")
    dec_tuple = dec.as_tuple()
    exp = dec_tuple.exponent
    if not isinstance(exp, int):  # pragma: no cover - guarded by dec.is_finite()
        raise ValueError(f"Non-finite monetary amount: {raw!r}")
    shifted_exp = exp + 2
    scaled = Decimal((dec_tuple.sign, dec_tuple.digits, shifted_exp))
    with localcontext() as ctx:
        ctx.prec = max(48, len(dec_tuple.digits) + max(0, shifted_exp) + 4)
        cents = scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def cents_to_decimal_str(cents: int) -> str:
    """Format signed integer cents as a 2-decimal string without currency symbols."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole}.{frac:02d}"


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


def canonicalize_decimal_value(value: Decimal, *, field: str = "amount") -> str:
    """Canonicalize an exact Decimal, rounding ROUND_HALF_UP to 18 fractional digits only when
    the value carries more than 18."""
    if not value.is_finite():
        raise ValueError(f"Non-finite decimal {field}: {value!r}")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -MAX_DECIMAL_FRACTIONAL_DIGITS:
        with localcontext() as ctx:
            ctx.prec = MAX_DECIMAL_RAW_LENGTH * 4
            try:
                value = value.quantize(
                    Decimal(1).scaleb(-MAX_DECIMAL_FRACTIONAL_DIGITS), rounding=ROUND_HALF_UP
                )
            except InvalidOperation as exc:
                raise ValueError(f"{field} is out of range") from exc
    return canonicalize_amount(format(value, "f"), field=field)


def sum_decimals(values: list[Decimal]) -> Decimal:
    """Sum Decimals exactly (the default 28-digit context would round wide values)."""
    with localcontext() as ctx:
        ctx.prec = MAX_DECIMAL_RAW_LENGTH * 4
        return sum(values, Decimal(0))


def canonicalize_quantity(raw: object) -> str:
    """Canonicalize a signed exact decimal quantity string."""
    return _canonicalize_decimal(raw, field="quantity", allow_negative=True)


def canonicalize_rate(raw: object) -> str:
    """Canonicalize a non-negative exact decimal rate string (rejects any `-`, even `-0`)."""
    return _canonicalize_decimal(raw, field="rate", allow_negative=False)


def canonicalize_amount(raw: object, *, field: str = "amount") -> str:
    """Canonicalize a signed exact decimal transaction amount string."""
    return _canonicalize_decimal(raw, field=field, allow_negative=True)


def amount_sign(canonical: str) -> int:
    """Return -1, 0, or 1 for a canonical decimal string."""
    if canonical == "0":
        return 0
    return -1 if canonical.startswith("-") else 1


def negate_amount(canonical: str) -> str:
    """Return the exact negation of a canonical decimal string."""
    if canonical == "0":
        return "0"
    if canonical.startswith("-"):
        return canonical[1:]
    return f"-{canonical}"


def amount_to_scaled_int(canonical: str) -> int:
    """Convert a canonical exact decimal string (<= 18 frac digits) to an int scaled by 10**18."""
    if canonical == "0":
        return 0
    negative = canonical.startswith("-")
    body = canonical[1:] if negative else canonical
    dot = body.find(".")
    if dot == -1:
        scaled = int(body) * DECIMAL_SCALE
    else:
        frac_str = body[dot + 1 :]
        frac_len = len(frac_str)
        if frac_len > MAX_DECIMAL_FRACTIONAL_DIGITS:
            raise ValueError(
                f"Decimal has more than {MAX_DECIMAL_FRACTIONAL_DIGITS} fractional digits"
            )
        whole_part = int(body[:dot]) if dot > 0 else 0
        frac_part = int(frac_str) if frac_len else 0
        frac_scale = _POW10[MAX_DECIMAL_FRACTIONAL_DIGITS - frac_len]
        scaled = whole_part * DECIMAL_SCALE + frac_part * frac_scale
    return -scaled if negative else scaled


def scaled_int_to_canonical_str(value: int) -> str:
    """Format an unbounded 10**18-scaled int as a canonical decimal string (unbounded width)."""
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), DECIMAL_SCALE)
    if frac == 0:
        return f"{sign}{whole}"
    frac_str = f"{frac:0{MAX_DECIMAL_FRACTIONAL_DIGITS}d}".rstrip("0")
    return f"{sign}{whole}.{frac_str}"


def cents_to_canonical_amount(cents: int) -> str:
    """Convert signed integer cents into an exact canonical decimal string."""
    return scaled_int_to_canonical_str(cents * (DECIMAL_SCALE // 100))


def amount_abs_sort_key(canonical: str) -> str:
    """Return a 38-digit zero-padded fixed-point key for |canonical| matching SQLite comparisons."""
    body = canonical[1:] if canonical.startswith("-") else canonical
    dot = body.find(".")
    if dot == -1:
        return f"{body.zfill(MAX_DECIMAL_TOTAL_DIGITS)}."
    return f"{body[:dot].zfill(MAX_DECIMAL_TOTAL_DIGITS)}{body[dot:]}"
