"""Lines of a transaction that would stop counting without hledger finding anything wrong.

Without the line break in front of it, an account is a part of the payee or of a comment. That's
allowed there, but the money isn't taken from it any more. A person who deleted a line break can't
have meant that. This is only for text that people write: a bank may send any payee.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterator
from dataclasses import dataclass

from .journal import comment_start, parts_of, posted_accounts
from .names import ACCOUNT_ROOTS

# An amount that follows an account, or what the account should hold.
_AMOUNT = r'(?:\s{2,}|\t\s*)(?:=[=*]*\s*)?[-+]?\s*(?:"[^"]*"|[^\s\d:;,"|]*)\s*[-+]?\s*\d'
# The books may not have the account yet. Its name can have single spaces.
_ROOT = f"(?:{'|'.join(ACCOUNT_ROOTS)}):"
_NEW_ACCOUNT = rf"{_ROOT}(?:(?!{_ROOT})(?:[^\s;|]| (?![\s;|])))+?"
# What may be in front of an account in a line that was made a comment.
_TAKEN_OUT_RE = re.compile(r"[\s;*!(\[]*")
# What's in front of an account in "paid with Assets:Wallet".
_MENTION_RE = re.compile(r"\S [(\[]?$")
_NOT_ONLY_AN_AMOUNT_RE = re.compile("[@{=]")


@dataclass(frozen=True)
class _Lost:
    account: str
    place: str  # what it's a part of
    line: int  # from 1
    has_amount: bool
    is_fine: bool = False  # it's only mentioned
    is_joined: bool = True  # by a deleted line break, going by the spaces in front of it

    @property
    def kind(self) -> tuple[str, bool, bool]:
        return self.account, self.place == "a comment", self.has_amount


def find_lost(
    text: str, before: str | None, accounts: Collection[str]
) -> tuple[str, int | None] | None:
    """What to tell about such a line, and which one it's in. `before` is the text in the books.

    What was like that before can stay, or nobody could change anything else in it.
    """
    text = text.replace("\r\n", "\n")
    before = (before or "").replace("\r\n", "\n")
    known = {*accounts, *posted_accounts(before)}
    number = len(set(posted_accounts(text)))
    is_alone = number <= 1 and not (before and len(set(posted_accounts(before))) <= 1)
    # Counted, because a line can run into a payee that has the same account in it already.
    had = Counter(lost.kind for lost in _find(before, known))
    for lost in _find(text, known):
        if had[lost.kind] > 0:
            had[lost.kind] -= 1
        elif not lost.is_fine or (is_alone and lost.is_joined):
            message = (
                f"{lost.account} is part of {lost.place} now, so its amount doesn't count. "
                "Put it on a line of its own."
            )
            return message, lost.line
    if not is_alone or _moves(text):
        return None
    if number == 0:
        return "This has no accounts, so no money moves. Add a line for each of them.", None
    return "This has only one account, so no money moves. Add the other one.", None


def _find(text: str, accounts: Collection[str]) -> Iterator[_Lost]:
    names = "|".join(map(re.escape, sorted(filter(None, accounts), key=len, reverse=True)))
    if not text:
        return
    # A virtual account is in brackets.
    amount = rf"(?(open)[)\]]?){_AMOUNT}"
    known = rf"(?:{names})(?:(?![\w:])|(?={names}))"  # another account can follow directly
    account = re.compile(
        rf"(?P<open>[(\[])?(?P<name>{_NEW_ACCOUNT}(?={amount}){f'|{known}' if names else ''})"
        rf"(?=(?P<amount>{amount})?)"
    )
    header, *lines = text.split("\n")
    start = comment_start(header)
    described = header if start < 0 else header[:start]
    for found in account.finditer(described):
        # Without a colon it can also be a word, such as "Savings".
        if ":" in found["name"] or found["amount"]:
            place = "the note" if "|" in described[: found.start("name")] else "the payee"
            yield _Lost(found["name"], place, 1, bool(found["amount"]))
    for number, line in enumerate([header if start >= 0 else "", *lines], 1):
        comment = line.find(";", comment_start(line) if number == 1 else _account_end(line))
        if comment < 0:
            continue
        for found in account.finditer(line, comment + 1):
            is_taken_out = not line[:comment].strip() and _TAKEN_OUT_RE.fullmatch(
                line, comment, found.start("name")
            )
            if not is_taken_out and (":" in found["name"] or found["amount"]):
                yield _Lost(
                    found["name"],
                    "a comment",
                    number,
                    has_amount=bool(found["amount"]),
                    is_fine=not found["amount"],
                    is_joined=not _MENTION_RE.search(line[: found.start("name")]),
                )


def _account_end(line: str) -> int:
    """Where a comment can start. After only one space, a semicolon belongs to the account."""
    found = re.match(r"\s+[^\s;](?:\S|\s(?=\S))*", line)
    return found.end() if found else 0


def _moves(text: str) -> bool:
    """Whether a transaction of a single account changes something, or hledger refuses it anyway."""
    postings = parts_of(text).postings
    amounts = [re.sub('"[^"]*"', "_", posting.amount) for posting in postings]
    symbols = {re.sub(r"[\d\s.,+-]", "", amount) for amount in amounts if amount}
    return (
        any(map(_NOT_ONLY_AN_AMOUNT_RE.search, amounts))
        or any(posting.account.lstrip("*! ").startswith("(") for posting in postings)
        or len(symbols) > 1
        or (len(postings) == 1 and re.search("[1-9]", amounts[0]) is not None)
    )
