"""Text from banks, made fit for a line of the books."""

from __future__ import annotations

import unicodedata

# What could end a line, or can't be saved.
_BREAKING = frozenset({"Cc", "Cs", "Zl", "Zp"})


def one_line(text: str) -> str:
    """The text without line breaks, and with single spaces."""
    return " ".join(
        "".join(" " if unicodedata.category(char) in _BREAKING else char for char in text).split()
    )


def for_a_line(text: str) -> str:
    """Text that can't be anything but text there: `;` starts a comment, and `|` splits it."""
    return one_line(text.replace(";", ",").replace("|", "/"))


def for_a_name(text: str) -> str:
    """The same for what an asset is called, where a quote would end it and a comma its tag."""
    return one_line(for_a_line(text).replace('"', "'").replace(",", " "))
