"""What people type into the search box, as arguments for an hledger report."""

from __future__ import annotations

import re

from ..books import exact_name, query_terms

# hledger's own terms. It takes any other word for a part of an account's name.
_HLEDGER_TERM_RE = re.compile(
    r"(?:acct|all|amt|any|code|cur|date2?|depth|desc|expr|note|payee|real|status|tag|type):"
)
# hledger joins `status:` terms with "or", so next to a typed one this has to be an expression.
TO_REVIEW = 'expr:(status:! and desc:"")'


def search_terms(text: str) -> list[str]:
    """Every word has to be somewhere in the transaction. hledger's own terms stay as they are."""
    return list(map(_term, query_terms(text)))


def _term(term: str) -> str:
    words = term
    is_opposite = False
    while words.startswith("not:"):
        words, is_opposite = words.removeprefix("not:"), not is_opposite
    if not words or _HLEDGER_TERM_RE.match(words):
        return term
    # For hledger, a word after `not:` is only a part of an account's name.
    return f"expr:({'not ' if is_opposite else ''}{_anywhere(words)})"


def _anywhere(words: str) -> str:
    """The payee, the note, or one of the accounts has these words, taken literally."""
    # There's no way to write a double quote inside of quotes, so any character may stand there.
    pattern = exact_name(words).removeprefix("^").removesuffix("$").replace('"', ".")
    return f'(desc:"{pattern}" or acct:"{pattern}")'


def account_inside(pattern: str) -> str:
    """Search text for what has an account like this besides what the search is about.

    hledger needs double quotes inside `any:`, and the search takes the single ones away. An
    apostrophe within a word is fine between those.
    """
    pattern = re.sub(r"(?<!\w)'|'(?!\w)|\"", ".", pattern)
    return f"any:'\"acct:{pattern}\"'"
