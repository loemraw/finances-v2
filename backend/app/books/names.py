"""Which account and asset names may be written into a journal."""

from __future__ import annotations

import unicodedata

from ..services.errors import DomainValidationError

ACCOUNT_ROOTS = ("Assets", "Liabilities", "Income", "Expenses", "Equity")

# Characters that could end the line, or that hledger may treat as a separator.
_BREAKING_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


def _breaks_a_line(name: str) -> bool:
    return (
        name != name.strip()
        or "  " in name
        or ";" in name
        or any(
            (char.isspace() and char != " ") or unicodedata.category(char) in _BREAKING_CATEGORIES
            for char in name
        )
    )


def account_name(name: str) -> str:
    """The name itself, once it's known to be safe to write into a journal."""
    root, *rest = name.split(":")
    if root not in ACCOUNT_ROOTS or not rest:
        raise DomainValidationError(
            "An account needs a name such as Assets:Checking, under "
            f"{', '.join(ACCOUNT_ROOTS[:-1])} or {ACCOUNT_ROOTS[-1]}."
        )
    if any(not part or _breaks_a_line(part) for part in rest):
        raise DomainValidationError(
            "The parts of an account name can't be empty, start or end with a space, or contain "
            "a semicolon, a line break or two spaces in a row."
        )
    return name


def asset_name(symbol: str) -> str:
    """The asset as written in a journal: VTI, or "VTI 2050" with quotes."""
    if not symbol or '"' in symbol or _breaks_a_line(symbol):
        raise DomainValidationError(
            "An asset name can't be empty, start or end with a space, or contain a quote, "
            "a semicolon, a line break or two spaces in a row."
        )
    if all(char.isalpha() or unicodedata.category(char) == "Sc" for char in symbol):
        return symbol
    return f'"{symbol}"'


def tag_value(value: str) -> str:
    """The value itself, once it's known to fit in a tag. hledger ends one at a comma."""
    if "," in value or (value and _breaks_a_line(value)):
        raise DomainValidationError(
            f"“{value.strip()}” can't be saved: it can't start or end with a space, or contain a "
            "comma, a semicolon, a line break or two spaces in a row."
        )
    return value
