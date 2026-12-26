"""Shared text and date validation helpers."""

from __future__ import annotations

import re
from datetime import date

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Years that leave room for the months around one.
MONTH_RE = re.compile(r"[1-8][0-9]{3}-(?:0[1-9]|1[0-2])")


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
