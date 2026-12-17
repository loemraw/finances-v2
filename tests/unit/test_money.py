"""Unit tests for integer minor-unit monetary and exact decimal quantity helpers."""

from __future__ import annotations

import pytest
from app.money import (
    amount_abs_sort_key,
    amount_sign,
    amount_to_scaled_int,
    canonicalize_amount,
    canonicalize_quantity,
    canonicalize_rate,
    cents_to_canonical_amount,
    cents_to_decimal_str,
    decimal_to_cents,
    negate_amount,
    scaled_int_to_canonical_str,
)
from app.validation import MAX_INT64, MIN_INT64


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 0),
        ("12.34", 1234),
        ("-42.50", -4250),
        ("100.005", 10001),
        (-9.99, -999),
        ("1234567890123456.124999999999999999", 123456789012345612),
        ("-1234567890123456.124999999999999999", -123456789012345612),
        ("1234567890123456.125", 123456789012345613),
        ("9" * 38, (10**38 - 1) * 100),
        ("-" + "9" * 38, -(10**38 - 1) * 100),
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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", "0"),
        ("-0", "0"),
        ("-0.00", "0"),
        ("-48.50", "-48.5"),
        ("48.50", "48.5"),
        ("0.00012345", "0.00012345"),
        ("1e-7", "0.0000001"),
        ("-1E+5", "-100000"),
        ("0.000000000000000001", "0.000000000000000001"),
        (
            "-12345678901234567890.123456789012345678",
            "-12345678901234567890.123456789012345678",
        ),
    ],
)
def test_canonicalize_amount_valid(raw: str, expected: str) -> None:
    assert canonicalize_amount(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        48.5,
        -4850,
        True,
        False,
        None,
        "",
        "   ",
        "abc",
        "NaN",
        "Infinity",
        "-Infinity",
        "1_000",
        "1e-19",
        "1" + "0" * 38,
        "0." + "0" * 80,
    ],
)
def test_canonicalize_amount_rejects_invalid(bad: object) -> None:
    with pytest.raises(ValueError):
        canonicalize_amount(bad)


def test_amount_sign_negate_scaled_int_and_unbounded_totals() -> None:
    assert amount_sign("0") == 0
    assert amount_sign("-0.000000000000000001") == -1
    assert amount_sign("0.000000000000000001") == 1

    assert negate_amount("0") == "0"
    assert negate_amount("-48.5") == "48.5"
    assert negate_amount("48.5") == "-48.5"

    # Exact decimal addition without float or 28-digit Decimal precision loss.
    exact_03 = amount_to_scaled_int("0.1") + amount_to_scaled_int("0.2")
    assert scaled_int_to_canonical_str(exact_03) == "0.3"

    # Totals exceeding 38 total digits preserve every digit without rounding or sci notation.
    big = "99999999999999999999.999999999999999999"  # 38 digits (20 int + 18 frac)
    big_sum = amount_to_scaled_int(big) * 100
    assert (
        scaled_int_to_canonical_str(big_sum)
        == "9999999999999999999999.9999999999999999"
    )

    huge_int = "9" * 38
    assert (
        scaled_int_to_canonical_str(amount_to_scaled_int(huge_int) * 2)
        == "1" + "9" * 37 + "8"
    )
    assert scaled_int_to_canonical_str(-amount_to_scaled_int(huge_int) * 2) == (
        "-1" + "9" * 37 + "8"
    )

    with pytest.raises(ValueError):
        amount_to_scaled_int("0." + "0" * 18 + "1")


@pytest.mark.parametrize(
    ("cents", "expected"),
    [
        (0, "0"),
        (1, "0.01"),
        (-1, "-0.01"),
        (50, "0.5"),
        (-4850, "-48.5"),
        (-100, "-1"),
        (350000, "3500"),
        (MIN_INT64, "-92233720368547758.08"),
        (MAX_INT64, "92233720368547758.07"),
    ],
)
def test_cents_to_canonical_amount(cents: int, expected: str) -> None:
    assert cents_to_canonical_amount(cents) == expected


def test_amount_abs_sort_key_preserves_exact_numeric_order() -> None:
    ordered = [
        "0",
        "0.000000000000000001",
        "0.000000000000000002",
        "0.05",
        "0.1",
        "0.2",
        "0.25",
        "1",
        "2",
        "9",
        "9.000000000000000001",
        "9.999999999999999999",
        "10",
        "10.000000000000000001",
        "100",
        "12345678901234567890.123456789012345678",
        "9" * 38,
    ]
    keys = [amount_abs_sort_key(val) for val in ordered]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(ordered)
    assert amount_abs_sort_key("-48.5") == amount_abs_sort_key("48.5")
