"""Unit tests for integer minor-unit monetary and exact decimal quantity helpers."""

from __future__ import annotations

import pytest
from app.money import (
    canonicalize_quantity,
    canonicalize_rate,
    cents_to_decimal_str,
    decimal_to_cents,
)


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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", "0"),
        ("-0", "0"),
        ("-0.00", "0"),
        ("0.000", "0"),
        ("0e-5", "0"),
        ("0.0000001", "0.0000001"),
        ("0.00000010", "0.0000001"),
        ("0.000000000000000001", "0.000000000000000001"),
        ("-0.000000000000000001", "-0.000000000000000001"),
        ("1e-7", "0.0000001"),
        ("1E+5", "100000"),
        ("5420.50", "5420.5"),
        ("-450.00", "-450"),
        ("  +42.100  ", "42.1"),
        ("0005.2500", "5.25"),
        (".5", "0.5"),
        ("5.", "5"),
        ("1" + "0" * 37, "1" + "0" * 37),
        (
            "12345678901234567890.123456789012345678",
            "12345678901234567890.123456789012345678",
        ),
        (
            "-12345678901234567890.123456789012345678",
            "-12345678901234567890.123456789012345678",
        ),
    ],
)
def test_canonicalize_quantity_valid(raw: str, expected: str) -> None:
    assert canonicalize_quantity(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        100,
        100.5,
        True,
        False,
        None,
        "",
        "   ",
        "abc",
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "1_000",
        "1,000",
        "$10.00",
        "0.0000000000000000001",  # 19 fractional digits
        "1e-19",  # 19 fractional digits
        "1" + "0" * 38,  # 39 total digits
        "1e38",  # 39 total digits
        "123456789012345678901.123456789012345678",  # 39 total digits
        "1e10000000",  # huge exponent DoS guard
        "1e-10000000",  # tiny exponent DoS guard
        "0." + "0" * 80,  # exceeds raw length guard
    ],
)
def test_canonicalize_quantity_rejects_invalid(bad: object) -> None:
    with pytest.raises(ValueError):
        canonicalize_quantity(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", "0"),
        ("0.00", "0"),
        ("+0", "0"),
        ("0e-5", "0"),
        ("0.00000010", "0.0000001"),
        ("295.50", "295.5"),
        ("  285  ", "285"),
        ("+1.250", "1.25"),
        ("1E+5", "100000"),
        ("640000", "640000"),
        ("0.000000000000000001", "0.000000000000000001"),
        (
            "12345678901234567890.123456789012345678",
            "12345678901234567890.123456789012345678",
        ),
    ],
)
def test_canonicalize_rate_valid(raw: str, expected: str) -> None:
    assert canonicalize_rate(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "-0",
        "-0.00",
        " -0 ",
        "-0e5",
        "-1",
        "-0.000000000000000001",
        1,
        1.5,
        True,
        None,
        "",
        "   ",
        "abc",
        "NaN",
        "-NaN",
        "Infinity",
        "1_000",
        "1e-19",  # 19 fractional digits
        "1" + "0" * 38,  # 39 total digits
        "0." + "0" * 80,  # exceeds raw length guard
    ],
)
def test_canonicalize_rate_rejects_invalid(bad: object) -> None:
    with pytest.raises(ValueError):
        canonicalize_rate(bad)
