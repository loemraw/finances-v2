"""Unit tests for exact decimal quantity and rate helpers."""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.money import canonicalize_quantity, canonicalize_rate, money_text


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


@pytest.mark.parametrize(
    ("number", "asset", "expected"),
    [
        ("-1700", "USD", "\N{MINUS SIGN}$1,700.00"),
        ("0", "USD", "$0.00"),
        ("12.345", "EUR", "€12.345"),
        ("90000", "JPY", "¥90,000"),
        ("-5", "VTI", "\N{MINUS SIGN}5 VTI"),
    ],
)
def test_money_text(number: str, asset: str, expected: str) -> None:
    assert money_text(Decimal(number), asset) == expected
