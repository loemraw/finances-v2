"""How hledger reads the text of one transaction, before it's saved.

hledger reads it at the very place it would be saved to, with everything around it that says how to
read it, such as an alias or a `decimal-mark` line. The other transactions are left out, so that it
takes as long with years of data as with none. They're only read for what depends on them: what an
account should hold after it (`= 100 USD`), and what was paid for shares that are sold by lot.

Nothing here is worked out by the app, apart from the line that each posting is on.
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..services.errors import DomainValidationError
from .accept import Workspace
from .hledger import (
    MAIN,
    Hledger,
    HledgerRefusal,
    exact_name,
    exactly,
    table,
    without_lot,
)
from .journal import (
    OTHER_ID,
    Document,
    encode,
    new_id,
    parts_of,
    posting_lines,
    single_transaction,
    transaction_id,
    with_id,
)
from .lost import find_lost
from .records import Snapshot
from .refusals import Known, ask_for_asset, example_asset, explain

# In a file of its own, hledger's messages have the line numbers of the text itself. An included
# file is read as if it stood where the `include` is. It's kept outside of the books' folder, where
# no `include` with a pattern finds it.
_FILE = "the-text.journal"
_PLACE_RE = re.compile(rf"{re.escape(_FILE)}:(\d+)(?:-(\d+))?(?::\d+)?:")
# These say nothing about how a transaction is read.
_NO_CONTEXT = ("price", "rule")
# What it takes to read a transaction without the others.
_ALONE = ["--ignore-assertions"]
_WITHOUT_LOTS = [*_ALONE, "--ignore-lots"]


class UnreadableError(DomainValidationError):
    """hledger refuses the text. `line` is where, from 1, if it's about a single line."""

    def __init__(self, message: str, line: int | None) -> None:
        super().__init__(message)
        self.line = line


@dataclass(frozen=True)
class ReadPosting:
    line: int  # in the text, from 1. Its first line for one that hledger adds by itself.
    account: str
    amounts: list[tuple[str, Decimal]]  # each with its asset
    is_rest: bool  # its amount was left out, so it takes what's left over
    is_new: bool  # the account isn't declared


@dataclass(frozen=True)
class ReadText:
    mark: str  # `!`, `*`, or empty
    postings: list[ReadPosting]


def read_text(
    text: str,
    entry_id: str | None,
    *,
    documents: Mapping[str, Document],
    known: Known,
    hledger: Hledger,
) -> ReadText:
    """What the transaction in the text would be if it were saved. Raises if hledger refuses it.

    `entry_id` is the transaction that the text is for, which it may not say itself any more.
    """
    cleaned, year = single_transaction(text)
    given = transaction_id(cleaned)
    if given and entry_id and given != entry_id:
        raise DomainValidationError(OTHER_ID)
    above = text.replace("\r\n", "\n").partition(cleaned)[0]
    refuse_lost(
        cleaned,
        _text_of(entry_id, documents),
        known.accounts,
        lines_above=above.count("\n"),
    )
    reader = _Reader(
        above=above,
        text=cleaned,
        entry_id=given or entry_id,
        year=year,
        documents=documents,
        known=known,
        hledger=hledger,
    )
    try:
        found = reader.ask(_ALONE)
        needs_others = found.has_lots or found.has_balance
    except UnreadableError:
        # It's about a lot that was bought in another transaction, unless this fails as well. What
        # `= 100 USD` adds depends on the others too.
        if not any("=" in posting.amount for posting in parts_of(cleaned).postings):
            reader.ask(_WITHOUT_LOTS)
        needs_others = True
    if needs_others:
        found = reader.ask([], with_others=True)
    return found.read(posting_lines(above + cleaned), example_asset(reader.lines, known.assets))


def refuse_lost(
    text: str, before: str | None, accounts: Collection[str], *, lines_above: int = 0
) -> None:
    """Raise if a line doesn't count any more that did in the text before."""
    if found := find_lost(text, before, accounts):
        message, line = found
        raise UnreadableError(message, line and line + lines_above)


def _text_of(entry_id: str | None, documents: Mapping[str, Document]) -> str | None:
    for document in documents.values() if entry_id else ():
        if entry_id and (index := document.find(entry_id)) is not None:
            return document.blocks[index].text
    return None


class _Reader:
    def __init__(
        self,
        *,
        above: str,
        text: str,
        entry_id: str | None,
        year: str,
        documents: Mapping[str, Document],
        known: Known,
        hledger: Hledger,
    ) -> None:
        self._above = above
        self._id = entry_id
        self._text = text
        self._file, self._index = self._place(documents, f"transactions/{year}.journal")
        self._documents = documents
        self._known = known
        self.lines = f"{above}{text}".split("\n")
        self._hledger = hledger

    def _place(self, documents: Mapping[str, Document], new_file: str) -> tuple[str, int | None]:
        """Where it stands in the books, or the file that it would be added to."""
        for name, document in documents.items():
            if self._id and (index := document.find(self._id)) is not None:
                return name, index
        # The main file includes the one that's started for a new year.
        return (new_file if new_file in documents else MAIN), None

    def ask(self, options: Sequence[str], *, with_others: bool = False) -> _Answer:
        text, query = self._text, []
        if with_others:
            entry_id = self._id or new_id()
            text = text if transaction_id(text) else with_id(text, entry_id)
            query = [f"tag:^id$={exact_name(entry_id)}"]
        listed = ["print", *query, *options]
        commands = [
            ["check", "commodities", *options],
            ["accounts", "--declared", *options],
            [*listed, "-O", "csv", *exactly(self._known.assets)],
            listed,
            [*listed, "-O", "json"],
        ]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
            Path(scratch, _FILE).write_bytes(encode(f"{self._above}{text}\n"))
            workspace = Workspace(Path(scratch), self._hledger)
            workspace.show(self._files(with_others))
            try:
                [_, *answers] = workspace.outputs(commands, "")
            except HledgerRefusal as exc:
                raise self._unreadable(str(exc)) from exc
        return _Answer(*answers)

    def _unreadable(self, said: str) -> UnreadableError:
        found = _PLACE_RE.search(said)
        line = int(found[1]) if found and found[2] in (None, found[1]) else None
        return UnreadableError(*explain(said, line, lines=self.lines, known=self._known))

    def _files(self, with_others: bool) -> Snapshot:
        files = {}
        for name, document in self._documents.items():
            parts = [
                block.text + block.gap
                if with_others
                or not (block.is_transaction or (block.key and block.key[0] in _NO_CONTEXT))
                else ""
                for block in document.blocks
            ]
            if name == self._file:
                include = f"include {'../' * (name.count('/') + 1)}{_FILE}\n"
                if self._index is None:
                    parts.append(f"\n{include}")
                else:
                    parts[self._index] = include
            files[name] = encode("".join(parts))
        return files


class _Answer:
    """What hledger says about the transaction, in the ways that together say all of it.

    Only the CSV has amounts with all their digits, only the JSON says which of them belong to one
    posting, and only the text says which amounts were left out.
    """

    def __init__(self, declared: str, amounts: str, printed: str, listed: str) -> None:
        self._declared = set(declared.splitlines())
        self._rows = table(amounts)
        self._written = [line for line in printed.split("\n")[1:] if _is_posting(line)]
        found: list[dict[str, Any]] = json.loads(listed)
        if len(found) != 1 or len(self._written) != len(found[0]["tpostings"]):
            raise DomainValidationError("The app can't tell how hledger reads this transaction.")
        self._transaction = found[0]
        self._postings: list[dict[str, Any]] = found[0]["tpostings"]

    @property
    def has_lots(self) -> bool:
        return any(
            amount["acostbasis"] is not None
            for posting in self._postings
            for amount in posting["pamount"]
        )

    @property
    def has_balance(self) -> bool:
        return any(posting["pbalanceassertion"] is not None for posting in self._postings)

    def read(self, lines: Sequence[int], example: str) -> ReadText:
        """`example` is an asset for the message about an amount that has none."""
        rows = iter(self._rows)
        postings = []
        # What a sale gained is added after the postings that are written, if it isn't among them.
        places = [*lines, *[1] * (len(self._postings) - len(lines))]
        for posting, line, written in zip(self._postings, places, self._written, strict=True):
            amounts = []
            found = posting["pamount"]
            # What's nothing in several assets is a single row.
            is_nothing = not any(amount["aquantity"]["decimalMantissa"] for amount in found)
            for _ in [None] if is_nothing else found:
                row = next(rows)
                number = Decimal(row["amount"])
                amounts.append((row["commodity"], number))
                if number and not row["commodity"]:
                    raise UnreadableError(ask_for_asset(f"{number:f}", example), line)
            account = without_lot(posting["paccount"])
            is_rest = posting["pbalanceassertion"] is None and _has_no_amount(written)
            postings.append(
                ReadPosting(line, account, amounts, is_rest, account not in self._declared)
            )
        marks = {"Pending": "!", "Cleared": "*"}
        return ReadText(marks.get(self._transaction["tstatus"], ""), postings)


def _is_posting(line: str) -> bool:
    return line[:1] == " " and not line.lstrip().startswith(";")


def _has_no_amount(line: str) -> bool:
    """Whether a posting that hledger printed has only an account, or also what it should hold."""
    after = re.split(r"\s{2,}", line.strip(), maxsplit=1)[1:]
    return not after or after[0][0] in ";="
