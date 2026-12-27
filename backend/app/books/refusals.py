"""What to tell a person when hledger refuses what they wrote.

hledger's messages are for someone who has the file open in an editor. They name its path and lines,
quote it with amounts that nobody typed, and suggest a directive. Here they become a sentence or two
about what's wrong and what to do. Whatever isn't known gets a general one.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import pairwise

from .names import asset_name

EXAMPLE_DATE = "2026-01-31"
_MOST_QUOTED = 60

_UNKNOWN_RE = re.compile(r'^(commodity|account) "(.*)" has not been declared', re.MULTILINE)
_SUM_RE = re.compile(r"sum should be 0 but is:? *(.+)")
_BALANCE_RE = re.compile(
    r"^Balance assertion failed in (?P<account>.+)\n[^\0]*"
    r"the asserted balance is: *(?P<written>.*)\n"
    r"but the calculated balance is: *(?P<counted>.*)$",
    re.MULTILINE,
)
_NO_LOTS_RE = re.compile(r"^no (.+) lots available for disposal from account (.+) on", re.MULTILINE)
_EMPTY_PART_RE = re.compile(r'^account name "(.*)" has an empty part', re.MULTILINE)
# A line of the books in a message, such as `16 | 2026-01-31 * Whole Foods`.
_QUOTED_RE = re.compile(r"^ *\d* \| (\d.*)$", re.MULTILINE)
_HEADER_RE = re.compile(r"(\d[^\s=]*)(?:=\S+)?\s*(?:[*!]\s*)?(?:\([^)]*\)\s*)?([^|;]*)")

# An account's name goes on until two spaces. hledger takes a tab for one.
_POSTING_RE = re.compile(
    r"\s+(?:[*!]\s*)?(?P<account>[^\s;](?:\S|\s(?=\S))*)(?:\s{2,}(?P<amount>[^;]*))?"
)
_NUMBER_RE = re.compile(r"[-+]?\s*\d[\d.,]*")
_BESIDES_AMOUNTS_RE = re.compile(r"\{[^}]*\}|\[[^]]*\]|\([^)]*\)")
_BETWEEN_AMOUNTS_RE = re.compile(r"@@?|==?\*?")


@dataclass(frozen=True)
class Known:
    """What the books have, to tell what someone may have meant."""

    accounts: Collection[str]
    assets: Collection[str]


def explain(
    said: str, line: int | None, *, lines: Sequence[str], known: Known
) -> tuple[str, int | None]:
    """What's wrong with a transaction in a sentence or two, and the line it's about, from 1.

    `said` is hledger's message, `line` the one it names, and `lines` are those that were typed.
    """
    written = lines[line - 1] if line and line <= len(lines) else ""
    unknown = _UNKNOWN_RE.search(said)
    if unknown and unknown[1] == "commodity" and not unknown[2]:
        return _ask_for_asset(lines, known)
    example = example_asset(lines, known.assets)
    if unknown:
        if unknown[1] == "commodity":  # hledger names the whole transaction then
            line = _line_with(unknown[2], lines) or line
        return _explain_unknown(unknown[1], unknown[2], known, example), line
    if "more than one" in said and "with no amount" in said:
        return _explain_missing_amounts(lines, known)
    if total := _SUM_RE.search(said):
        for number, text in enumerate(lines[1:], 2):
            if ":" in _amount_in(text):  # the next line ran into it, without a space in between
                return _explain_line(text, False, example), number
        if len(list(filter(_POSTING_RE.match, lines[1:]))) == 1:
            return "This has only one part. Add a line for where the money went or came from.", None
        return (
            f"The amounts add up to {total[1].strip()} instead of 0. Change one of them, or leave "
            "one out, which then takes the rest.",
            None,
        )
    if "all have the same sign" in said:
        return (
            "All amounts have the same sign, so one side is missing. Add a line for where the "
            "money went or came from.",
            None,
        )
    if balance := _BALANCE_RE.search(said):
        return (
            f"{balance['account']} would have {_amount(balance['counted'])} after this, and not "
            f"the {_amount(balance['written'])} after the “=”.",
            line,
        )
    if lots := _NO_LOTS_RE.search(said):
        return f"By then {lots[2]} has no {lots[1]} that was bought like this.", line
    if named := _EMPTY_PART_RE.search(said):
        return (
            f"“{named[1]}” has a colon too many. There's a name before and after each one.",
            line,
        )
    if "not a valid date" in said:
        return f"“{written.split()[0]}” isn't a date. Write one such as {EXAMPLE_DATE}.", line
    if "partial date" in said:
        return f"Something here should be a date, such as {EXAMPLE_DATE}.", line
    if "closing bracket" in said:
        return "There's an opening bracket without a closing one.", line
    if written:
        return _explain_line(written, line == 1, example), line
    return "hledger can't read this transaction. Is something in it written unusually?", None


def explain_elsewhere(said: str, known: Known) -> str:
    """The same for a change that hledger refuses because of something else in the books."""
    if unknown := _UNKNOWN_RE.search(said):
        return _explain_unknown(unknown[1], unknown[2], known, example_asset([], known.assets))
    if balance := _BALANCE_RE.search(said):
        quoted = _QUOTED_RE.search(said)
        header = _HEADER_RE.match(quoted[1]) if quoted else None
        name, day = (header[2].strip(), f"on {header[1]}") if header else ("", "later")
        return (
            f"{balance['account']} would have {_amount(balance['counted'])} then, but "
            f"{f'“{name}”' if name else 'a transaction'} {day} says that it has "
            f"{_amount(balance['written'])}. Nothing was changed."
        )
    return "With this change, hledger can't read the books any more, so nothing was changed."


def only_one(lines: Sequence[str], *, has_date: bool) -> str:
    """Why a text isn't exactly one transaction."""
    if not any(line.strip() for line in lines):
        return f"There's nothing here. A transaction starts with its date, such as {EXAMPLE_DATE}."
    if not has_date:
        return f"The first line has to start with a full date, such as {EXAMPLE_DATE}."
    for before, line in pairwise(lines):
        if not before.strip() and line[:1].isspace() and line.strip():
            return "There's an empty line in between, where a transaction ends. Take it out."
        if line.strip() and not line[0].isspace():
            if line[0].isdigit():
                break
            return f"“{_quoted(line)}” starts at the very left. Put a few spaces before it."
    return "This is more than one transaction. Write only one here."


def ask_for_asset(number: str, asset: str) -> str:
    return (
        f"What is the {number} an amount of? Write it behind the number, such as "
        f"“{number} {asset_name(asset)}”."
    )


def _ask_for_asset(lines: Sequence[str], known: Known) -> tuple[str, int | None]:
    asset = example_asset(lines, known.assets)
    for number, line in enumerate(lines[1:], 2):
        for amount in _BETWEEN_AMOUNTS_RE.split(_amount_in(line)):
            if _NUMBER_RE.fullmatch(amount.strip()):
                return ask_for_asset(amount.strip(), asset), number
    return f"What is it an amount of? Write it behind the number, such as “20 {asset}”.", None


def _line_with(asset: str, lines: Sequence[str]) -> int | None:
    """The line with an amount of it."""
    symbol = re.compile(rf"(?<![^\W\d_]){re.escape(asset)}(?![^\W\d_])")
    for number, line in enumerate(lines[1:], 2):
        posting = _POSTING_RE.match(line)
        if posting and symbol.search(posting["amount"] or ""):
            return number
    return None


def example_asset(lines: Sequence[str], assets: Collection[str]) -> str:
    """One that the text has already, or else a common one of the books."""
    words = [word for line in lines[1:] for word in _amount_in(line).replace('"', " ").split()]
    plain = sorted(asset for asset in assets if asset.isalpha())
    return next((word for word in [*words, "USD", *plain] if word in assets), "USD")


def _amount_in(line: str) -> str:
    """What follows the account, without its dates and prices of lots, and without a comment."""
    posting = _POSTING_RE.match(line)
    return _BESIDES_AMOUNTS_RE.sub("", (posting and posting["amount"]) or "")


def _explain_unknown(kind: str, name: str, known: Known, example: str) -> str:
    if kind == "commodity":
        return f"Your books have no asset called {name}. Use one of yours, such as {example}."
    if parts := _joined_amount(name, known):
        return _ask_for_spaces(*parts)
    if re.match("(Income|Expenses):.", name):
        return f"Your books have no category called {name} yet."
    if re.match("(Assets|Liabilities):.", name):
        return f"Your books have no account called {name}. Add it on the Accounts page first."
    return f"Your books have no account or category called {name}."


def _explain_missing_amounts(lines: Sequence[str], known: Known) -> tuple[str, int | None]:
    for number, line in enumerate(lines[1:], 2):
        posting = _POSTING_RE.match(line)
        if not posting or (posting["amount"] or "").strip():
            continue
        if parts := _joined_amount(posting["account"], known):
            return _ask_for_spaces(*parts), number
    return "Only one line can be without an amount, because that one takes the rest.", None


def _joined_amount(name: str, known: Known) -> tuple[str, str] | None:
    """An account and its amount, if there's only one space between them."""
    for space in reversed([found.start() for found in re.finditer(r"\s", name)]):
        account, amount = name[:space], name[space + 1 :]
        number = _NUMBER_RE.search(amount)
        if not number:
            continue
        asset = (amount[: number.start()] + amount[number.end() :]).strip(' -+"')
        if asset in known.assets or (account in known.accounts and not re.search(r"\s", asset)):
            return account, amount
    return None


def _ask_for_spaces(account: str, amount: str) -> str:
    return f"Put two spaces between “{account}” and “{amount}”. With one, it's all a name."


def _explain_line(line: str, is_first: bool, asset: str) -> str:
    amount = "" if is_first else _amount_in(line).strip()
    if amount.endswith("@"):
        return f"After “@” comes a price, such as 10 {asset}."
    if amount.endswith("="):
        return f"After “=” comes what the account has then, such as 100 {asset}."
    if amount:
        return (
            f"“{_quoted(amount)}” isn't an amount. Write a number and what it's an amount of, such "
            f"as 20 {asset}."
        )
    return f"hledger can't read “{_quoted(line)}”. Is something in it written unusually?"


def _quoted(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _MOST_QUOTED else f"{text[:_MOST_QUOTED].rstrip()}…"


def _amount(said: str) -> str:
    """An amount in a message, where hledger writes only 0 if there's nothing."""
    return said.strip() or "0"
