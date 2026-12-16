"""Unit tests for integer minor-unit monetary conversion helpers."""

from __future__ import annotations

import pytest
from app.money import cents_to_decimal_str, decimal_to_cents


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 0),
        ("12.34", 1234),
        ("-42.50", -4250),
        ("100.005", 10001),
        (-9.99, -999),
    ],
)
def test_decimal_to_cents(raw: str | float, expected: int) -> None:
    assert decimal_to_cents(raw) == expected


def test_decimal_to_cents_rejects_invalid_values() -> None:
    with pytest.raises(ValueError):
        decimal_to_cents("not-a-number")
    with pytest.raises(ValueError):
        decimal_to_cents("NaN")


@pytest.mark.parametrize(
    ("cents", "expected"),
    [
        (0, "0.00"),
        (1234, "12.34"),
        (-5, "-0.05"),
        (-4250, "-42.50"),
    ],
)
def test_cents_to_decimal_str(cents: int, expected: str) -> None:
    assert cents_to_decimal_str(cents) == expected
