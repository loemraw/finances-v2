"""Shared timestamp, text, symbol, currency, and integer validation helpers."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime

DIGITS_RE = re.compile(r"[0-9]+")
ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_INT64 = -(2**63)
MAX_INT64 = 2**63 - 1


def parse_positive_int64_str(raw: object, *, field: str = "value") -> int:
    """Parse a trimmed base-10 positive integer string (ASCII digits only, leading zeros allowed).

    Raises ValueError for malformed or non-positive input and OverflowError for well-formed
    values beyond int64, so callers can treat the latter as an unknown ID rather than bad syntax.
    """
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    digits = raw.strip()
    if not DIGITS_RE.fullmatch(digits):
        raise ValueError(f"{field} must be a base-10 positive integer string")
    significant = digits.lstrip("0")
    if not significant:
        raise ValueError(f"{field} must be at least 1")
    # Compare lengths first: int() refuses digit strings beyond CPython's 4300-digit limit.
    if len(significant) > len(str(MAX_INT64)) or int(significant) > MAX_INT64:
        raise OverflowError(f"{field} is out of 64-bit signed integer range")
    return int(significant)


def in_int64_range(value: int) -> bool:
    """Return True if value fits within signed 64-bit integer bounds."""
    return MIN_INT64 <= value <= MAX_INT64


def validate_int64(raw: object, *, field: str = "value") -> int:
    """Verify raw is an integer (not bool) within signed 64-bit bounds."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{field} must be an integer")
    if not in_int64_range(raw):
        raise ValueError(f"{field} is out of 64-bit signed integer range")
    return raw


def normalize_iso_date(raw: object, *, field: str = "date") -> str:
    """Validate a strict 10-char ISO calendar date YYYY-MM-DD."""
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a YYYY-MM-DD calendar date string")
    if not ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"{field} must be in YYYY-MM-DD format")
    try:
        date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid calendar date") from exc
    return raw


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


def normalize_required_currency(raw: object, *, field: str = "currency") -> str:
    """Normalize a required 3-letter uppercase ASCII ISO-4217 code."""
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    cleaned = raw.strip().upper()
    if not ISO_CURRENCY_RE.fullmatch(cleaned):
        raise ValueError(f"{field} must be a 3-letter uppercase ISO-4217 code")
    return cleaned


def normalize_optional_currency(raw: object, *, field: str = "currency") -> str | None:
    """Normalize an optional 3-letter uppercase ASCII ISO-4217 code; rejects blank strings."""
    if raw is None:
        return None
    return normalize_required_currency(raw, field=field)


def normalize_reason(raw: object) -> str:
    """Normalize a ledger commit reason (1..200 trimmed non-blank characters)."""
    return normalize_required_text(raw, field="reason", max_length=200)
