"""Shared timestamp, text, symbol, currency, and valuation validation helpers."""

from __future__ import annotations

import re
from datetime import UTC, datetime

ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
MIN_INT64 = -(2**63)
MAX_INT64 = 2**63 - 1


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_utc_timestamp(raw: object, *, field: str = "timestamp") -> str:
    """Parse a timezone-aware ISO-8601 datetime and truncate to UTC whole seconds."""
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be an ISO-8601 datetime string")
    trimmed = raw.strip()
    if not trimmed:
        raise ValueError(f"{field} must not be blank")
    try:
        parsed = datetime.fromisoformat(trimmed)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid ISO-8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone offset or 'Z'")
    try:
        utc_dt = parsed.astimezone(UTC).replace(microsecond=0)
    except OverflowError as exc:
        raise ValueError(f"{field} is out of representable UTC datetime range") from exc
    return utc_dt.isoformat().replace("+00:00", "Z")


def normalize_required_text(raw: object, *, field: str, max_length: int) -> str:
    """Trim a required text field and verify length 1..max_length."""
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{field} must not be blank")
    if len(cleaned) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return cleaned


def normalize_optional_text(raw: object, *, field: str, max_length: int) -> str | None:
    """Trim an optional text field; blank normalizes to None."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return cleaned


def normalize_optional_symbol(raw: object) -> str | None:
    """Normalize an optional asset symbol: trimmed, uppercased, 1..32, no internal whitespace."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("symbol must be a string")
    cleaned = raw.strip().upper()
    if not cleaned:
        return None
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("symbol must not contain internal whitespace")
    if len(cleaned) > 32:
        raise ValueError("symbol must be at most 32 characters")
    return cleaned


def normalize_optional_currency(raw: object) -> str | None:
    """Normalize an optional 3-letter uppercase ASCII ISO-4217 code; rejects blank strings."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("valuation_currency must be a string")
    cleaned = raw.strip().upper()
    if not ISO_CURRENCY_RE.fullmatch(cleaned):
        raise ValueError("valuation_currency must be a 3-letter uppercase ISO-4217 code")
    return cleaned


def normalize_reason(raw: object) -> str:
    """Normalize a ledger commit reason (1..200 trimmed non-blank characters)."""
    return normalize_required_text(raw, field="reason", max_length=200)


def validate_valuation_pair(
    market_value_cents: int | None,
    valuation_currency: str | None,
) -> tuple[int | None, str | None]:
    """Enforce valuation coupling and 64-bit integer bounds."""
    if market_value_cents is not None:
        if isinstance(market_value_cents, bool) or not isinstance(market_value_cents, int):
            raise ValueError("market_value_cents must be an integer")
        if market_value_cents < MIN_INT64 or market_value_cents > MAX_INT64:
            raise ValueError("market_value_cents is out of 64-bit signed integer range")
        resolved_currency = valuation_currency if valuation_currency is not None else "USD"
        return market_value_cents, resolved_currency

    if valuation_currency is not None:
        raise ValueError("valuation_currency cannot be provided when market_value_cents is null")
    return None, None
