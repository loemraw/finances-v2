"""What people type into the search box, as arguments for an hledger report."""

from __future__ import annotations

import re

from ..books import exact_name, query_terms

# hledger's own terms. It takes any other word for a part of an account's name.
_HLEDGER_TERM_RE = re.compile(
    r"not:|(?:acct|all|amt|any|code|cur|date2?|depth|desc|expr|note|payee|real|status|tag|type):"
)
# hledger joins `status:` terms with "or", so next to a typed one this has to be an expression.
TO_REVIEW = 'expr:(status:! and desc:"")'


def search_terms(text: str) -> list[str]:
    """Every word has to be somewhere in the transaction. hledger's own terms stay as they are."""
    return [term if _HLEDGER_TERM_RE.match(term) else _anywhere(term) for term in query_terms(text)]


def _anywhere(words: str) -> str:
    """The payee, the note, or one of the accounts has these words, taken literally."""
    # There's no way to write a double quote inside of quotes, so any character may stand there.
    pattern = exact_name(words).removeprefix("^").removesuffix("$").replace('"', ".")
    return f'expr:(desc:"{pattern}" or acct:"{pattern}")'
